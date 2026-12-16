"""
특수 모드 포맷(SkeletonMerge / ComputeShader 기반 스키닝 등) 호환성 전담 모듈.
통상 파이프라인(creater.py, preprocessor.py, exporter.py)과 분리하여 유지보수할 수 있도록 모아둡니다.
"""
import json
import os
import re

_STRIDE_RE = re.compile(r"^\s*stride\s*=", re.IGNORECASE)
_FORMAT_RE = re.compile(r"^\s*format\s*=", re.IGNORECASE)
_KV_RE = re.compile(r"^(?P<k>[^=]+)=(?P<v>.+)$")
_COMMENT_SPLIT_RE = re.compile(r";|#")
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


# ---------------------------------------------------------------------------
# SkeletonMerge (LLSkel / LLMEXT_MERGE_BONES.hlsl) 감지 및 안내
# (원본 Blend.buf 본 번호는 변형하지 않고 유지하며, 감지 정보만 사용자에게 알림)
# ---------------------------------------------------------------------------

def _parse_merge_bones_hlsl(hlsl_path: str):
    """
    LLMEXT_MERGE_BONES.hlsl의 MergedRow()에서 각 입력 슬롯(t0, t1, ...)별
    (bone_offset, bone_count)을 추출합니다.
    반환: {slot_idx: (bone_offset, bone_count)}
    """
    if not hlsl_path or not os.path.isfile(hlsl_path):
        return {}
    try:
        with open(hlsl_path, "r", encoding="utf-8", errors="replace") as f:
            src = f.read()
    except OSError:
        return {}

    m_fn = re.search(r"MergedRow\s*\([^)]*\)\s*\{", src)
    if not m_fn:
        return {}
    body = src[m_fn.end():]
    m_end = re.search(r"\n\s*\[numthreads|\n\s*void\s+main\b", body)
    if m_end:
        body = body[: m_end.start()]

    slot_ranges = {}
    prev_row = 0
    if_re = re.compile(r"if\s*\(\s*id\s*<\s*(\d+)\s*\)\s*\{([^}]*)\}", re.S)
    for m in if_re.finditer(body):
        limit_row = int(m.group(1))
        block = m.group(2)
        if limit_row <= prev_row:
            continue
        t_refs = [int(x) for x in re.findall(r"\bt(\d+)\s*\[", block)]
        if not t_refs:
            prev_row = limit_row
            continue
        slot_idx = t_refs[0]
        bone_offset = prev_row // 3
        bone_count = (limit_row - prev_row) // 3
        # Rebase(t1[12], t1[13], t1[14], t0[15], ...) 에서 앵커 본 인덱스 추출 (선택)
        anchor_bone = None
        m_anc = re.search(rf"\bt{slot_idx}\s*\[\s*(\d+)\s*\]", block)
        if m_anc:
            anchor_bone = int(m_anc.group(1)) // 3
        if bone_count > 0:
            slot_ranges[slot_idx] = (bone_offset, bone_count, anchor_bone)
        prev_row = limit_row

    return slot_ranges


def detect_skeleton_merge_layout(ini_text, mod_dir: str):
    """
    모드 .ini에서 SkeletonMerge(LLMEXT_MERGE_BONES.hlsl) 구조를 감지하고
    메타데이터 딕셔너리를 반환합니다.
    반환: {'hlsl': str, 'total_bones': int, 'parts': {tag_lower: {...}}} 또는 {}
    """
    from . import ini_parser

    order, sections = ini_parser.parse_ini(ini_text)

    merge_shader_secs = {}
    for sec_name in order:
        if not sec_name.lower().startswith("customshader"):
            continue
        for ln in sections.get(sec_name, []) or ():
            m = _KV_RE.match(ln)
            if not m:
                continue
            k = m.group("k").strip().lower()
            v = _COMMENT_SPLIT_RE.split(m.group("v").strip(), 1)[0].strip().strip('"').strip("'")
            if k == "cs" and "merge_bones" in v.lower():
                hlsl_path = os.path.normpath(os.path.join(mod_dir, v))
                if os.path.isfile(hlsl_path):
                    merge_shader_secs[sec_name.lower()] = (v, hlsl_path)
                break

    if not merge_shader_secs:
        return {}

    slot_to_tag = {}
    hlsl_rel = None
    hlsl_abs = None
    for sec_name in order:
        lines = sections.get(sec_name, []) or ()
        called_hlsl = None
        cur_slots = {}
        for ln in lines:
            m = _KV_RE.match(ln)
            if not m:
                continue
            k = m.group("k").strip().lower()
            v = _COMMENT_SPLIT_RE.split(m.group("v").strip(), 1)[0].strip().strip('"').strip("'")
            if k == "run" and v.lower() in merge_shader_secs:
                called_hlsl = merge_shader_secs[v.lower()]
            else:
                mt = re.match(r"^cs-t(\d+)$", k)
                if mt:
                    v_clean = v
                    if v_clean.lower().startswith("ref "):
                        v_clean = v_clean[4:].strip()
                    elif v_clean.lower().startswith("copy "):
                        v_clean = v_clean[5:].strip()
                    if v_clean.lower() != "null":
                        cur_slots[int(mt.group(1))] = v_clean
        if called_hlsl and cur_slots:
            hlsl_rel, hlsl_abs = called_hlsl
            for s_idx, res_name in cur_slots.items():
                tag = res_name.split("_")[-1] if "_" in res_name else res_name
                slot_to_tag[s_idx] = tag
            break

    if not hlsl_abs or not slot_to_tag:
        return {}

    slot_ranges = _parse_merge_bones_hlsl(hlsl_abs)
    if not slot_ranges:
        return {}

    parts = {}
    total_bones = 0
    for s_idx, tag in slot_to_tag.items():
        if s_idx in slot_ranges:
            off, cnt, anchor = slot_ranges[s_idx]
            parts[tag.lower()] = {
                "slot": s_idx,
                "tag": tag,
                "offset": off,
                "count": cnt,
                "bone_range": [off, off + cnt - 1],
                "anchor_bone": anchor,
            }
            if off + cnt > total_bones:
                total_bones = off + cnt

    if not parts:
        return {}

    return {
        "format": "LLSkel",
        "hlsl": (hlsl_rel or "").replace("\\", "/"),
        "total_bones": total_bones,
        "parts": parts,
    }


def export_skeleton_merge_metadata(op, export_dir: str, mod_path: str, matchings: dict, bpy_texts):
    """
    [SkeletonMerge 흔적 보존 + 감지 알림]
    내보내기 대상 모드가 스켈레톤 병합(LLMEXT_MERGE_BONES.hlsl) 모드인 경우:
      1) 원본 Blend.buf 본 번호는 변형하지 않고 유지합니다.
      2) export_dir에 'skeleton_merge.json'을 생성해 파츠별 본 오프셋과
         내보내진 컴포넌트명(예: DracaeneLower / DracaeneUpper) 매핑을 기록합니다.
         (export_vb.py의 copy_tree가 이 파일을 output 폴더로 함께 복사합니다.)
      3) 사용자에게 스켈레톤 병합 감지 알림을 표시합니다.
    반환: 생성된 skeleton_merge.json 경로 또는 None
    """
    if not export_dir or not mod_path or not matchings:
        return None

    detected_entries = []
    report_summaries = []

    for mod_name, mobj in (matchings or {}).items():
        text = bpy_texts.get(mod_name) if bpy_texts else None
        if text is None and bpy_texts:
            text = bpy_texts.get(mod_name.replace("\\", "/"))
        if text is None:
            continue
        mod_full = os.path.normpath(os.path.join(mod_path, mod_name))
        mod_dir = os.path.dirname(mod_full) or mod_path
        info = detect_skeleton_merge_layout(text, mod_dir)
        if not info:
            continue

        # matchings의 Blend.buf 치환 정보와 파츠 태그 매칭 -> 내보낸 컴포넌트명 기록
        repls = (mobj or {}).get("replacements") or {}
        parts_list = []
        for part in sorted(info["parts"].values(), key=lambda x: x["offset"]):
            entry = dict(part)
            tag_l = part["tag"].lower()
            exported_blend = None
            component = None
            for orig, repl_list in repls.items():
                if not orig or "blend" not in orig.lower() or not orig.lower().endswith(".buf"):
                    continue
                if tag_l in orig.lower():
                    items = repl_list if isinstance(repl_list, list) else [repl_list]
                    if items:
                        exported_blend = items[0].get("final_base") or items[0].get("new_base")
                        if exported_blend and exported_blend.lower().endswith("blend.buf"):
                            component = exported_blend[: -len("Blend.buf")]
                    break
            entry["exported_blend"] = exported_blend
            entry["component"] = component
            parts_list.append(entry)

        detected_entries.append(
            {
                "format": info["format"],
                "source_ini": mod_name.replace("\\", "/"),
                "hlsl": info["hlsl"],
                "total_bones": info["total_bones"],
                "parts": parts_list,
            }
        )
        summary = ", ".join(
            f"{p.get('component') or p['tag']}: {p['offset']}~{p['offset'] + p['count'] - 1}"
            for p in parts_list
        )
        report_summaries.append(f"{os.path.basename(mod_name)} ({summary})")

    if not detected_entries:
        return None

    payload = detected_entries[0] if len(detected_entries) == 1 else {"entries": detected_entries}
    out_path = os.path.join(export_dir, "skeleton_merge.json")
    try:
        os.makedirs(export_dir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        if op is not None:
            op.report({"WARNING"}, f"skeleton_merge.json 저장 실패: {e}")
        return None

    if op is not None:
        op.report(
            {"WARNING"},
            "[스켈레톤 병합 모드 감지] skeleton_merge.json 생성 완료 — "
            + " / ".join(report_summaries),
        )
    return out_path


