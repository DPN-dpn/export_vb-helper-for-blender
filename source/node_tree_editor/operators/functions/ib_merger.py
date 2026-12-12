import array
import os
import re
from . import ini_parser

_KV_RE = re.compile(r"^(?P<k>[^=]+)=(?P<v>.+)$")
_COMMENT_SPLIT_RE = re.compile(r";|#")
_DRAWINDEXED_RE = re.compile(
    r"^(\s*drawindexed\s*=\s*[^,]+,\s*)(\d+)(\s*,.*)$", re.IGNORECASE
)
_VB_SLOT_KEYS = ("vb0", "vb1", "vb2")


def _clean_val(raw: str) -> str:
    return _COMMENT_SPLIT_RE.split(raw.strip(), 1)[0].strip().strip('"').strip("'")


def _norm_rel(path: str) -> str:
    return os.path.normpath(path).replace("\\", "/").lower() if path else ""


def _parse_format_kind(fmt_str: str) -> str:
    s = (fmt_str or "").upper()
    if "R16" in s:
        return "R16_UINT"
    return "R32_UINT"


def extract_ini_ib_meta(text):
    """
    텍스트 블록(또는 문자열)을 defunctionalized 파싱하여:
      - file_to_order: {norm_path_or_base_lower: (sec_idx, line_idx)}
      - file_to_format: {norm_path_or_base_lower: "R16_UINT" | "R32_UINT"}
      - file_to_stride: {norm_path_or_base_lower: int}
    를 반환합니다.
    """
    order, sections = ini_parser.parse_defunctionalized_ini(text)

    res_to_file = {}   # resource_sec_lower -> (norm_path, base_lower)
    file_to_format = {}
    file_to_stride = {}

    for sec_name in order:
        if not sec_name.lower().startswith("resource"):
            continue
        lines = sections.get(sec_name, []) or []
        fname = None
        fmt_kind = None
        stride_val = None
        for ln in lines:
            m = _KV_RE.match(ln)
            if not m:
                continue
            k = m.group("k").strip().lower()
            v = _clean_val(m.group("v"))
            if not v:
                continue
            if k == "filename":
                fname = v
            elif k == "format":
                fmt_kind = _parse_format_kind(v)
            elif k == "stride":
                try:
                    stride_val = int(v)
                except ValueError:
                    pass
        if not fname:
            continue
        fn_norm = _norm_rel(fname)
        fn_base = os.path.basename(fn_norm)
        res_to_file[sec_name.lower()] = (fn_norm, fn_base)
        if fmt_kind:
            file_to_format[fn_norm] = fmt_kind
            file_to_format.setdefault(fn_base, fmt_kind)
        if stride_val and stride_val > 0:
            file_to_stride[fn_norm] = stride_val
            file_to_stride.setdefault(fn_base, stride_val)

    # defunctionalized된 실행 순서대로 ib = <Resource> 첫 등장 위치 및 외부 vb 스왑 여부 기록
    file_to_order = {}
    swapped_ib_files = set()
    normal_ib_files = set()

    for sec_idx, sec_name in enumerate(order):
        if sec_name.lower().startswith("resource"):
            continue
        lines = sections.get(sec_name, []) or []
        vb_swapped = False
        vb_backup_res = set()

        for line_idx, ln in enumerate(lines):
            stripped_l = ln.strip().lower()
            if stripped_l == "endif" or stripped_l == "else" or stripped_l.startswith("elif "):
                vb_swapped = False
                continue

            m = _KV_RE.match(ln)
            if not m:
                continue
            k = m.group("k").strip().lower()
            v_raw = _clean_val(m.group("v")).lower()
            v = v_raw
            if v.startswith("copy "):
                v = v[5:].strip()
            elif v.startswith("ref "):
                v = v[4:].strip()

            # ResourceBak = copy vb0 / ref vb0 형태 백업 리소스 감지
            if v in _VB_SLOT_KEYS and k not in _VB_SLOT_KEYS:
                vb_backup_res.add(k)
                continue

            # IB 섹션 내에서 vb0/vb1/vb2를 다른 리소스로 교체하는 경우 감지
            if k in _VB_SLOT_KEYS:
                if v == "null" or v in vb_backup_res:
                    vb_swapped = False
                else:
                    vb_swapped = True
                continue

            if k != "ib":
                continue

            mapped = res_to_file.get(v)
            if mapped is None:
                continue
            fn_norm, fn_base = mapped
            if vb_swapped:
                swapped_ib_files.add(fn_norm)
                swapped_ib_files.add(fn_base)
            else:
                normal_ib_files.add(fn_norm)
                normal_ib_files.add(fn_base)
            pos = (sec_idx, line_idx)
            if fn_norm not in file_to_order:
                file_to_order[fn_norm] = pos
            if fn_base not in file_to_order:
                file_to_order[fn_base] = pos

    # 외부 vb 스왑 블록에서만 쓰이는 IB 집합
    vb_swapped_only = swapped_ib_files - normal_ib_files

    return {
        "file_to_order": file_to_order,
        "file_to_format": file_to_format,
        "file_to_stride": file_to_stride,
        "vb_swapped_ibs": vb_swapped_only,
    }


def get_ini_meta_cached(bpy_texts, mod_name: str, cache: dict):
    if not mod_name:
        return None
    if mod_name in cache:
        return cache[mod_name]
    text = bpy_texts.get(mod_name)
    if text is None:
        text = bpy_texts.get(mod_name.replace("\\", "/"))
    if text is None:
        cache[mod_name] = None
        return None
    meta = extract_ini_ib_meta(text)
    cache[mod_name] = meta
    return meta


def get_ib_order_key(meta: dict, filename: str):
    if not meta or not filename:
        return None
    fmap = meta.get("file_to_order") or {}
    fn_norm = _norm_rel(filename)
    if fn_norm in fmap:
        return fmap[fn_norm]
    return fmap.get(os.path.basename(fn_norm))


def get_ib_format(meta: dict, filename: str) -> str:
    if not meta or not filename:
        return "R32_UINT"
    fmap = meta.get("file_to_format") or {}
    fn_norm = _norm_rel(filename)
    return fmap.get(fn_norm) or fmap.get(os.path.basename(fn_norm)) or "R32_UINT"


def get_buf_stride(meta: dict, filename: str):
    if not meta or not filename:
        return None
    smap = meta.get("file_to_stride") or {}
    fn_norm = _norm_rel(filename)
    return smap.get(fn_norm) or smap.get(os.path.basename(fn_norm))


def is_ib_vb_swapped(meta: dict, filename: str) -> bool:
    """copy vb0 / vb0 교체 등 외부 파츠 버퍼 스왑 구간에서만 쓰이는 IB인지 반환합니다."""
    if not meta or not filename:
        return False
    swapped = meta.get("vb_swapped_ibs") or set()
    fn_norm = _norm_rel(filename)
    return (fn_norm in swapped) or (os.path.basename(fn_norm) in swapped)


def get_ib_index_count(ib_path: str, ib_format: str) -> int:
    if not ib_path or not os.path.isfile(ib_path):
        return 0
    elem_size = 2 if ib_format == "R16_UINT" else 4
    try:
        return os.path.getsize(ib_path) // elem_size
    except OSError:
        return 0


def adjust_drawindexed_offsets(op, ini_contents: dict, res_offset_map: dict) -> int:
    """
    IB 병합으로 인해 각 원본 IB가 병합된 IB 내에서 시작하는 인덱스 오프셋(res_offset_map)만큼
    ini의 'drawindexed = count, start_index, base_vertex' 구문의 start_index를 보정합니다.
    반드시 replacer.replace_strings()가 리소스 섹션명을 통합하기 전에 호출해야 합니다.
    """
    if not ini_contents or not res_offset_map:
        return 0

    order = ini_contents.get("order", []) or []
    sections = ini_contents.get("sections", {}) or {}
    adjusted_count = 0

    for sec_name in order:
        if sec_name.lower().startswith("resource"):
            continue
        lines = sections.get(sec_name, []) or []
        if not lines:
            continue

        cur_offset = None
        new_lines = []
        modified = False

        for ln in lines:
            m_kv = _KV_RE.match(ln)
            if m_kv:
                k = m_kv.group("k").strip().lower()
                if k == "ib":
                    v = _clean_val(m_kv.group("v")).lower()
                    if v.startswith("copy "):
                        v = v[5:].strip()
                    elif v.startswith("ref "):
                        v = v[4:].strip()
                    cur_offset = res_offset_map.get(v)
                    new_lines.append(ln)
                    continue

            if cur_offset:
                m_di = _DRAWINDEXED_RE.match(ln)
                if m_di:
                    old_start = int(m_di.group(2))
                    new_start = old_start + cur_offset
                    new_lines.append(f"{m_di.group(1)}{new_start}{m_di.group(3)}")
                    adjusted_count += 1
                    modified = True
                    continue

            new_lines.append(ln)

        if modified:
            sections[sec_name] = new_lines

    if adjusted_count > 0 and op is not None:
        op.report(
            {"INFO"},
            f"IB 병합에 맞춰 drawindexed start_index {adjusted_count}개를 보정했습니다",
        )

    return adjusted_count


def resolve_mod_file(mod_path: str, mod_name: str, orig: str, dir_cache: dict):
    if not mod_path or not orig:
        return None
    mod_full = os.path.normpath(os.path.join(mod_path, mod_name or ""))
    mod_dir = os.path.dirname(mod_full) or mod_path
    src = os.path.normpath(os.path.join(mod_dir, orig))
    if os.path.isfile(src):
        return src
    if os.path.isabs(orig) and os.path.isfile(orig):
        return orig

    orig_base = os.path.basename(orig)
    for target_dir in (mod_dir, mod_path):
        norm_d = os.path.normcase(os.path.normpath(target_dir))
        cached = dir_cache.get(norm_d)
        if cached is None:
            cached = {}
            if os.path.isdir(target_dir):
                for root, _, files in os.walk(target_dir):
                    for fn in files:
                        cached.setdefault(fn, os.path.join(root, fn))
            dir_cache[norm_d] = cached
        found = cached.get(orig_base)
        if found and os.path.isfile(found):
            return found
    return None


def get_position_vertex_count(
    bpy_texts, mod_path: str, mod_name: str, pos_filename: str, dir_cache: dict, meta_cache: dict
):
    if not mod_path or not pos_filename:
        return None
    pos_path = resolve_mod_file(mod_path, mod_name, pos_filename, dir_cache)
    if not pos_path:
        return None
    meta = get_ini_meta_cached(bpy_texts, mod_name, meta_cache)
    stride = get_buf_stride(meta, pos_filename)
    if not stride or stride <= 0:
        return None
    try:
        size = os.path.getsize(pos_path)
    except OSError:
        return None
    if size <= 0 or (size % stride) != 0:
        return None
    return size // stride


def is_ib_compatible_with_vcount(ib_path: str, ib_format: str, vertex_count: int) -> bool:
    """IB 파일 내 최대 정점 인덱스가 vertex_count 미만인지 검사합니다."""
    if not ib_path or not os.path.isfile(ib_path) or not vertex_count or vertex_count <= 0:
        return True
    try:
        with open(ib_path, "rb") as f:
            data = f.read()
    except OSError:
        return True
    if not data:
        return True

    elem_size = 2 if ib_format == "R16_UINT" else 4
    usable = (len(data) // elem_size) * elem_size
    if usable == 0:
        return True

    try:
        import numpy as np

        dt = np.uint16 if elem_size == 2 else np.uint32
        arr = np.frombuffer(data[:usable], dtype=dt)
        if arr.size == 0:
            return True
        return int(arr.max()) < vertex_count
    except Exception:
        code = "H" if elem_size == 2 else "I"
        arr = array.array(code)
        arr.frombytes(data[:usable])
        if not arr:
            return True
        return max(arr) < vertex_count


def merge_ib_binary_files(source_entries, dst_path: str):
    """
    source_entries: [(src_path, ib_format), ...] 순서대로 하나의 .ib 파일로 병합합니다.
    포맷이 섞여 있으면 R32_UINT로 통일합니다.
    반환: (merged_count, final_format)
    """
    valid = [(p, fmt) for p, fmt in source_entries if p and os.path.isfile(p)]
    if not valid:
        return 0, "R32_UINT"

    all_r16 = all(fmt == "R16_UINT" for _, fmt in valid)
    final_fmt = "R16_UINT" if all_r16 else "R32_UINT"

    chunks = []
    for src_path, fmt in valid:
        with open(src_path, "rb") as f:
            data = f.read()
        if not data:
            continue
        if final_fmt == "R32_UINT" and fmt == "R16_UINT":
            usable = (len(data) // 2) * 2
            try:
                import numpy as np

                arr16 = np.frombuffer(data[:usable], dtype=np.uint16)
                chunks.append(arr16.astype(np.uint32).tobytes())
            except Exception:
                a16 = array.array("H")
                a16.frombytes(data[:usable])
                a32 = array.array("I", a16)
                chunks.append(a32.tobytes())
        else:
            chunks.append(data)

    dst_dir = os.path.dirname(dst_path)
    if dst_dir:
        os.makedirs(dst_dir, exist_ok=True)
    with open(dst_path, "wb") as f:
        for ch in chunks:
            f.write(ch)

    return len(valid), final_fmt
