"""
스켈레톤 병합 애드온(SkeletonMerge / LLSkel 등) 호환성 전담 모듈.

내보내기 시 원본 모드에 포함된 스켈레톤 병합 메타데이터를 감지하고,
내보낸 폴더 상태에서도 스켈레톤 병합 애드온이 인식할 수 있도록 보존합니다.
  - 원본 .ini의 `; SKELETON_MERGE_META = ...` 주석 블록 보존
  - 기존 `skeleton_merge.json` 보존 또는 HLSL(MergeBones.hlsl / LLMEXT_MERGE_BONES.hlsl) /
    META 주석 기반 `skeleton_merge.json` 생성
  - export_vb.py 연동 실행 후 최종 출력 폴더에도 메타데이터가 유지되도록 보장
"""
import json
import os
import re
import shutil

_KV_RE = re.compile(r"^(?P<k>[^=]+)=(?P<v>.+)$")
_COMMENT_SPLIT_RE = re.compile(r";|#")
_META_LINE_RE = re.compile(
    r"^\s*;\s*SKELETON_MERGE_META\s*=\s*(.+)$", re.IGNORECASE
)
_BLOCK_BEGIN = "; >>> SKELETON_MERGE_BLOCK_BEGIN"
_BLOCK_END = "; <<< SKELETON_MERGE_BLOCK_END"


def _is_merge_bones_hlsl(path_str: str) -> bool:
    """MergeBones.hlsl / LLMEXT_MERGE_BONES.hlsl 등 본 병합 셰이더 파일인지 판별합니다."""
    if not path_str:
        return False
    low = path_str.replace("\\", "/").lower()
    base = os.path.basename(low)
    return ("merge_bones" in base) or ("mergebones" in base)


def _iter_raw_lines(ini_text):
    if hasattr(ini_text, "lines"):
        return [ln.body for ln in ini_text.lines]
    if isinstance(ini_text, str):
        return ini_text.splitlines()
    return []


def extract_skeleton_merge_meta_lines(ini_text) -> list:
    """원본 .ini 텍스트에서 `; SKELETON_MERGE_META = ...` 주석 라인을 추출합니다."""
    found = []
    seen = set()
    for raw in _iter_raw_lines(ini_text):
        stripped = raw.strip()
        if not stripped.startswith(";"):
            continue
        if _META_LINE_RE.match(stripped):
            if stripped not in seen:
                seen.add(stripped)
                found.append(stripped)
    return found


def _parse_meta_json_from_line(meta_line: str):
    """`; SKELETON_MERGE_META = {...}` 라인에서 JSON 객체를 파싱합니다."""
    m = _META_LINE_RE.match((meta_line or "").strip())
    if not m:
        return None
    raw_json = m.group(1).strip()
    try:
        obj = json.loads(raw_json)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _parse_merge_bones_hlsl(hlsl_path: str) -> dict:
    """
    MergeBones.hlsl / LLMEXT_MERGE_BONES.hlsl의 MergedRow()에서 각 입력 슬롯(t0, t1, ...)별
    (bone_offset, bone_count, anchor_bone)을 추출합니다.
    반환: {slot_idx: (bone_offset, bone_count, anchor_bone)}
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
    body = src[m_fn.end() :]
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
        # Rebase(t1[3], t1[4], t1[5], t0[21], ...) 에서 앵커 본 인덱스 추출 (선택)
        anchor_bone = None
        m_anc = re.search(rf"\bt{slot_idx}\s*\[\s*(\d+)\s*\]", block)
        if m_anc:
            anchor_bone = int(m_anc.group(1)) // 3
        if bone_count > 0:
            slot_ranges[slot_idx] = (bone_offset, bone_count, anchor_bone)
        prev_row = limit_row

    return slot_ranges


def _find_merge_shader_bindings(order, sections, merge_shader_secs):
    """섹션 목록에서 CustomShader(본 병합) 호출과 cs-t* 슬롯 바인딩을 찾습니다."""
    for sec_name in order:
        lines = sections.get(sec_name, []) or ()
        called_hlsl = None
        cur_slots = {}
        for ln in lines:
            m = _KV_RE.match(ln)
            if not m:
                continue
            k = m.group("k").strip().lower()
            v = (
                _COMMENT_SPLIT_RE.split(m.group("v").strip(), 1)[0]
                .strip()
                .strip('"')
                .strip("'")
            )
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
            slot_to_tag = {}
            for s_idx, res_name in cur_slots.items():
                tag = res_name.split("_")[-1] if "_" in res_name else res_name
                slot_to_tag[s_idx] = tag
            return hlsl_rel, hlsl_abs, slot_to_tag
    return None, None, {}


def detect_skeleton_merge_layout(ini_text, mod_dir: str) -> dict:
    """
    모드 .ini에서 스켈레톤 병합(MergeBones.hlsl / LLMEXT_MERGE_BONES.hlsl) 구조를 감지하고
    메타데이터 딕셔너리를 반환합니다.
    반환: {'format': str, 'hlsl': str, 'total_bones': int, 'parts': {tag_lower: {...}}} 또는 {}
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
            v = (
                _COMMENT_SPLIT_RE.split(m.group("v").strip(), 1)[0]
                .strip()
                .strip('"')
                .strip("'")
            )
            if k == "cs" and _is_merge_bones_hlsl(v):
                hlsl_path = os.path.normpath(os.path.join(mod_dir, v))
                if os.path.isfile(hlsl_path):
                    merge_shader_secs[sec_name.lower()] = (v, hlsl_path)
                break

    if not merge_shader_secs:
        return {}

    hlsl_rel, hlsl_abs, slot_to_tag = _find_merge_shader_bindings(
        order, sections, merge_shader_secs
    )
    if not hlsl_abs or not slot_to_tag:
        # cs-t* 바인딩과 run = CustomShader*가 분리된 CommandList인 경우 인라인 전개 후 재탐색
        d_order, d_sections = ini_parser.parse_defunctionalized_ini(ini_text)
        hlsl_rel, hlsl_abs, slot_to_tag = _find_merge_shader_bindings(
            d_order, d_sections, merge_shader_secs
        )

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

    hlsl_norm = (hlsl_rel or "").replace("\\", "/")
    fmt_name = "LLSkel" if "llmext" in hlsl_norm.lower() else "SkeletonMerge"
    return {
        "format": fmt_name,
        "hlsl": hlsl_norm,
        "total_bones": total_bones,
        "parts": parts,
    }


def _build_layout_from_meta_json(meta_obj: dict) -> dict:
    """`; SKELETON_MERGE_META = {...}` JSON에서 skeleton_merge.json 호환 레이아웃을 생성합니다."""
    if not isinstance(meta_obj, dict):
        return {}
    raw_parts = meta_obj.get("parts")
    if not isinstance(raw_parts, list) or not raw_parts:
        return {}

    parts = {}
    total_bones = 0
    for idx, p in enumerate(raw_parts):
        if not isinstance(p, dict):
            continue
        tag = str(p.get("name") or f"Part{idx}")
        off = int(p.get("bone_offset", 0) or 0)
        cnt = int(p.get("bone_count", 0) or 0)
        if cnt <= 0:
            continue
        parts[tag.lower()] = {
            "slot": idx,
            "tag": tag,
            "offset": off,
            "count": cnt,
            "bone_range": [off, off + cnt - 1],
            "anchor_bone": p.get("anchor_self_bone"),
        }
        if off + cnt > total_bones:
            total_bones = off + cnt

    if not parts:
        return {}

    return {
        "format": "SkeletonMerge",
        "hlsl": "",
        "total_bones": total_bones,
        "parts": parts,
    }


def _collect_candidate_mod_inis(mod_path: str, matchings: dict, bpy_texts) -> list:
    """
    검사 대상 (mod_name, text_block, mobj) 목록을 반환합니다.
    matchings에 포함된 .ini를 우선하고, 별도 .ini 파일로 분리된 모드 텍스트 블록도 함께 확인합니다.
    """
    candidates = []
    seen_keys = set()

    def _get_text(name):
        if not bpy_texts:
            return None
        t = bpy_texts.get(name)
        if t is None:
            t = bpy_texts.get(name.replace("\\", "/"))
        return t

    for mod_name, mobj in (matchings or {}).items():
        text = _get_text(mod_name)
        if text is None:
            continue
        key = mod_name.replace("\\", "/").lower()
        seen_keys.add(key)
        candidates.append((mod_name, text, mobj))

    if bpy_texts and mod_path:
        for text in bpy_texts:
            name = getattr(text, "name", "")
            if not name or not name.lower().endswith(".ini"):
                continue
            key = name.replace("\\", "/").lower()
            if key in seen_keys:
                continue
            full_path = os.path.normpath(os.path.join(mod_path, name))
            if os.path.isfile(full_path):
                seen_keys.add(key)
                candidates.append((name, text, {}))

    return candidates


def _find_existing_skeleton_merge_json(mod_path: str, candidates: list):
    """원본 모드 폴더(또는 .ini 상위 폴더)에 기존 skeleton_merge.json이 있으면 경로를 반환합니다."""
    checked = set()
    dirs = [mod_path]
    for mod_name, _, _ in candidates:
        mod_full = os.path.normpath(os.path.join(mod_path, mod_name))
        dirs.append(os.path.dirname(mod_full) or mod_path)

    for d in dirs:
        if not d:
            continue
        norm_d = os.path.normcase(os.path.normpath(d))
        if norm_d in checked:
            continue
        checked.add(norm_d)
        cand = os.path.join(d, "skeleton_merge.json")
        if os.path.isfile(cand):
            return cand
    return None


def _append_meta_lines_to_ini_file(ini_path: str, meta_lines: list) -> bool:
    """대상 .ini 파일 하단에 `; SKELETON_MERGE_META = ...` 블록이 없으면 추가합니다."""
    if not ini_path or not os.path.isfile(ini_path) or not meta_lines:
        return False
    try:
        with open(ini_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError:
        return False

    existing = {ln.strip() for ln in content.splitlines() if ln.strip().startswith(";")}
    missing = [ln for ln in meta_lines if ln.strip() not in existing]
    if not missing:
        return False

    block = "\n".join(["", _BLOCK_BEGIN, *missing, _BLOCK_END, ""])
    sep = "" if content.endswith("\n") else "\n"
    try:
        with open(ini_path, "w", encoding="utf-8") as f:
            f.write(content + sep + block)
        return True
    except OSError:
        return False


def export_skeleton_merge_metadata(
    op,
    export_dir: str,
    mod_path: str,
    matchings: dict,
    bpy_texts,
    ini_out_path: str = None,
) -> dict:
    """
    [스켈레톤 병합 애드온 호환 메타데이터 보존]
    내보내기 대상 모드가 스켈레톤 병합 모드인 경우:
      1) 원본 .ini의 `; SKELETON_MERGE_META = ...` 주석 블록을 내보낸 .ini 하단에 보존합니다.
      2) 원본 폴더에 기존 `skeleton_merge.json`이 있으면 복사하고,
         없으면 MergeBones.hlsl / LLMEXT_MERGE_BONES.hlsl 또는 META 주석으로부터
         `export_dir/skeleton_merge.json`을 생성합니다.
      3) export_vb.py 후처리에서 재확인할 수 있도록 상태 딕셔너리를 반환합니다.
    """
    if not export_dir or not mod_path:
        return {}

    candidates = _collect_candidate_mod_inis(mod_path, matchings, bpy_texts)

    # 1) 모든 원본 .ini에서 ; SKELETON_MERGE_META = ... 수집
    all_meta_lines = []
    seen_meta = set()
    meta_by_mod = {}
    for mod_name, text, _ in candidates:
        lines = extract_skeleton_merge_meta_lines(text)
        if lines:
            meta_by_mod[mod_name] = lines
            for ln in lines:
                if ln not in seen_meta:
                    seen_meta.add(ln)
                    all_meta_lines.append(ln)

    # 2) 내보낸 .ini 파일 하단에 ; SKELETON_MERGE_META = ... 보존
    ini_target = ini_out_path
    if not ini_target and os.path.isdir(export_dir):
        for fn in os.listdir(export_dir):
            if fn.lower().endswith(".ini"):
                ini_target = os.path.join(export_dir, fn)
                break

    meta_appended = False
    if all_meta_lines and ini_target:
        meta_appended = _append_meta_lines_to_ini_file(ini_target, all_meta_lines)

    # 3) skeleton_merge.json 보존 또는 생성
    json_out_path = os.path.join(export_dir, "skeleton_merge.json")
    json_bytes = None
    report_summaries = []

    existing_json = _find_existing_skeleton_merge_json(mod_path, candidates)
    if existing_json:
        try:
            os.makedirs(export_dir, exist_ok=True)
            shutil.copy2(existing_json, json_out_path)
            with open(json_out_path, "rb") as f:
                json_bytes = f.read()
            report_summaries.append("기존 skeleton_merge.json 보존")
        except Exception as e:
            if op is not None:
                op.report({"WARNING"}, f"기존 skeleton_merge.json 복사 실패: {e}")

    if json_bytes is None:
        # matchings 전체의 replacements 합집합 (별도 .ini 분리 케이스에서도 Blend 매칭 가능)
        merged_repls = {}
        for _, mobj in (matchings or {}).items():
            for orig, repl_list in ((mobj or {}).get("replacements") or {}).items():
                merged_repls.setdefault(orig, repl_list)

        detected_entries = []
        for mod_name, text, mobj in candidates:
            mod_full = os.path.normpath(os.path.join(mod_path, mod_name))
            mod_dir = os.path.dirname(mod_full) or mod_path
            info = detect_skeleton_merge_layout(text, mod_dir)
            if not info and mod_name in meta_by_mod:
                for ml in meta_by_mod[mod_name]:
                    meta_obj = _parse_meta_json_from_line(ml)
                    info = _build_layout_from_meta_json(meta_obj)
                    if info:
                        break
            if not info:
                continue

            repls = ((mobj or {}).get("replacements") or {}) or merged_repls
            parts_list = []
            for part in sorted(info["parts"].values(), key=lambda x: x["offset"]):
                entry = dict(part)
                tag_l = part["tag"].lower()
                exported_blend = None
                component = None
                for orig, repl_list in repls.items():
                    if (
                        not orig
                        or "blend" not in orig.lower()
                        or not orig.lower().endswith(".buf")
                    ):
                        continue
                    if tag_l in orig.lower():
                        items = (
                            repl_list if isinstance(repl_list, list) else [repl_list]
                        )
                        if items:
                            exported_blend = items[0].get("final_base") or items[0].get(
                                "new_base"
                            )
                            if exported_blend and exported_blend.lower().endswith(
                                "blend.buf"
                            ):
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

        if detected_entries:
            payload = (
                detected_entries[0]
                if len(detected_entries) == 1
                else {"entries": detected_entries}
            )
            try:
                os.makedirs(export_dir, exist_ok=True)
                json_text = json.dumps(payload, ensure_ascii=False, indent=2)
                json_bytes = json_text.encode("utf-8")
                with open(json_out_path, "wb") as f:
                    f.write(json_bytes)
            except Exception as e:
                if op is not None:
                    op.report({"WARNING"}, f"skeleton_merge.json 저장 실패: {e}")
                json_bytes = None

    if not json_bytes and not all_meta_lines:
        return {}

    if op is not None:
        details = []
        if json_bytes:
            details.append("skeleton_merge.json")
        if meta_appended:
            details.append("INI SKELETON_MERGE_META")
        tail = (" — " + " / ".join(report_summaries)) if report_summaries else ""
        op.report(
            {"WARNING"},
            f"[스켈레톤 병합 모드 감지] {', '.join(details)} 보존 완료{tail}",
        )

    return {
        "json_bytes": json_bytes,
        "meta_lines": all_meta_lines,
    }


def ensure_skeleton_merge_in_output(op, output_paths: list, state: dict):
    """
    export_vb.py 실행 및 output 이동 후, 최종 출력 폴더에도
    skeleton_merge.json과 .ini 하단 `; SKELETON_MERGE_META = ...`가 유지되도록 보장합니다.
    """
    if not state or not output_paths:
        return

    json_bytes = state.get("json_bytes")
    meta_lines = state.get("meta_lines") or []
    if not json_bytes and not meta_lines:
        return

    target_dirs = []
    for p in output_paths:
        if p and os.path.isdir(p):
            target_dirs.append(p)
        elif p and os.path.isfile(p):
            parent = os.path.dirname(p)
            if parent and parent not in target_dirs:
                target_dirs.append(parent)

    for out_dir in target_dirs:
        if json_bytes:
            dst_json = os.path.join(out_dir, "skeleton_merge.json")
            if not os.path.isfile(dst_json):
                try:
                    with open(dst_json, "wb") as f:
                        f.write(json_bytes)
                    if op is not None:
                        op.report(
                            {"INFO"},
                            f"[스켈레톤 병합] 출력 폴더에 skeleton_merge.json 복원: {dst_json}",
                        )
                except OSError as e:
                    if op is not None:
                        op.report(
                            {"WARNING"},
                            f"[스켈레톤 병합] skeleton_merge.json 복원 실패: {e}",
                        )

        if meta_lines:
            try:
                for fn in os.listdir(out_dir):
                    if fn.lower().endswith(".ini"):
                        _append_meta_lines_to_ini_file(
                            os.path.join(out_dir, fn), meta_lines
                        )
            except OSError:
                pass
