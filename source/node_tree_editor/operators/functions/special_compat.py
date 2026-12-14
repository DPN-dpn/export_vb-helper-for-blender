"""
특수 모드 포맷(SkeletonMerge / ComputeShader 기반 스키닝 등) 호환성 전담 모듈.
통상 파이프라인(creater.py, preprocessor.py)과 분리하여 유지보수할 수 있도록 모아둡니다.
"""
import re

_STRIDE_RE = re.compile(r"^\s*stride\s*=", re.IGNORECASE)
_FORMAT_RE = re.compile(r"^\s*format\s*=", re.IGNORECASE)
_BUF_SUFFIXES = ("position", "blend", "texcoord")


def _strip_buf_suffix(res_name_lower: str) -> str:
    for sfx in _BUF_SUFFIXES:
        if res_name_lower.endswith(sfx):
            return res_name_lower[: -len(sfx)]
    return res_name_lower


def infer_hash_from_sibling_buffers(
    sec_name: str, target_key: str, slot_overrides: dict, resolve_real_hash
):
    """
    [SkeletonMerge / CS 스키닝 대응]
    vb0 등에 직접 바인딩되지 않고 ComputeShader(cs-t*)에서만 참조되는 버퍼 리소스(예: Position)가
    해시를 찾지 못했을 때, 같은 이름 접두사(예: ResourceDracaeneBodyLegs*)를 공유하는
    형제 버퍼(Blend/Texcoord 등)의 오버라이드 해시로부터 해당 컴포넌트의 target_key 해시를 역추론합니다.

    반환: (hash_val, classification) 또는 (None, None)
    """
    if not sec_name or not target_key or not slot_overrides:
        return None, None

    sec_lower = sec_name.lower()
    base_prefix = _strip_buf_suffix(sec_lower)
    if not base_prefix or base_prefix == sec_lower:
        return None, None

    for sibling_key in ("blend_vb", "texcoord_vb", "position_vb"):
        if sibling_key == target_key:
            continue
        for t_res_lower, t_hash, mfi in slot_overrides.get(sibling_key, ()):
            if not t_res_lower or not t_hash:
                continue
            if _strip_buf_suffix(t_res_lower) == base_prefix:
                h, cls = resolve_real_hash(t_hash, target_key, mfi)
                if h and h != t_hash:
                    return h, cls
    return None, None


def strip_vb_format_for_export_vb(op, order, sections):
    """
    [SkeletonMerge / CS 스키닝 대응]
    ComputeShader SRV 바인딩을 위해 stride가 있는 버텍스 버퍼(Position/Blend/Texcoord)
    Resource 섹션에 'format = R32_FLOAT' 등이 함께 적혀 있는 경우,
    export_vb.py의 collect_ib_data()가 이를 .ib 파일로 오인하지 않도록 format 줄을 제거합니다.
    """
    stripped_secs = []
    for sec_name in order:
        if not sec_name.lower().startswith("resource"):
            continue
        lines = sections.get(sec_name, []) or []
        if not lines:
            continue
        has_stride = any(_STRIDE_RE.match(ln) for ln in lines)
        if not has_stride:
            continue
        if not any(_FORMAT_RE.match(ln) for ln in lines):
            continue
        sections[sec_name] = [ln for ln in lines if not _FORMAT_RE.match(ln)]
        stripped_secs.append(sec_name)

    if stripped_secs and op is not None:
        op.report(
            {"INFO"},
            f"[특수 포맷 호환] 버텍스 버퍼의 CS용 format 제거 완료 ({len(stripped_secs)}개)",
        )

    return order, sections
