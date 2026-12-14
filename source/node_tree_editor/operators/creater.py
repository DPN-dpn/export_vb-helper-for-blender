import bpy
from bpy.types import Operator
from bpy.props import StringProperty
import json
import re
from ...data import text_data_block
from ...core import properties as prep_properties
from .functions.ini_parser import parse_ini
from .functions import special_compat, ib_merger

# 사전 컴파일 정규식 (노드 생성 시 반복 컴파일 방지)
_KV_RE = re.compile(r"^(?P<k>[^=]+)=(?P<v>.+)$")
_HASH_RE = re.compile(r"^\s*hash\s*=\s*(.+)$", re.IGNORECASE)
_COMMENT_SPLIT_RE = re.compile(r";|#")
_TYPE_RE = re.compile(r"^\s*type\s*=", re.IGNORECASE)
_FORMAT_RE = re.compile(r"^\s*format\s*=", re.IGNORECASE)
_PS_T_RE = re.compile(r"^ps-t\d+$")

_BUF_SLOT_MAP = {
    "ib": ("EVBH_IBSocket", "ib"),
    "vb2": ("EVBH_BlendSocket", "blend_vb"),
    "vb0": ("EVBH_PositionSocket", "position_vb"),
    "vb1": ("EVBH_TexcoordSocket", "texcoord_vb"),
}


def _strip_ini_val(raw_val: str) -> str:
    return _COMMENT_SPLIT_RE.split(raw_val, 1)[0].strip().strip('"').strip("'")


def _build_ini_index(sections):
    """
    단일 패스로 ini 섹션들의 해시, match_first_index, run 역참조,
    버퍼/텍스처 리소스 역참조 및 폴백 슬롯 인덱스를 구축합니다.
    """
    sec_hashes = {}      # sec_name -> [hash_str, ...]
    sec_mfi = {}         # sec_name -> mfi_str
    run_callers = {}     # target_lower -> [caller_sec_name, ...]
    buf_refs = {}        # target_lower -> [(caller_sec_name, k_lower), ...]
    tex_refs = {}        # target_lower -> [(caller_sec_name, k_orig, k_lower), ...]
    slot_overrides = {   # target_key -> [(target_res_lower, hash_str, mfi), ...]
        "position_vb": [],
        "blend_vb": [],
        "texcoord_vb": [],
        "ib": [],
    }

    for sec_name, lines in sections.items():
        hashes = []
        mfi = None
        last_hash = None
        last_slots = {}  # target_key -> target_res_lower

        for ln in lines or ():
            m_h = _HASH_RE.match(ln)
            if m_h:
                hv = _strip_ini_val(m_h.group(1))
                if hv:
                    hashes.append(hv)
                    last_hash = hv
                continue

            m = _KV_RE.match(ln)
            if not m:
                continue
            k_orig = m.group("k").strip()
            k_lower = k_orig.lower()
            v_clean = _strip_ini_val(m.group("v"))
            if not v_clean:
                continue
            v_lower = v_clean.lower()

            if k_lower == "match_first_index":
                if mfi is None:
                    mfi = v_clean
                continue

            if k_lower == "run":
                run_callers.setdefault(v_lower, []).append(sec_name)
                continue

            # copy / ref 접두어 제거
            v_target = v_lower
            if v_target.startswith("copy "):
                v_target = v_target[5:].strip()
            elif v_target.startswith("ref "):
                v_target = v_target[4:].strip()

            if k_lower in _BUF_SLOT_MAP:
                buf_refs.setdefault(v_target, []).append((sec_name, k_lower))
                _, target_key = _BUF_SLOT_MAP[k_lower]
                last_slots[target_key] = v_lower
            elif (
                k_lower == "this"
                or k_lower.startswith("resource\\")
                or _PS_T_RE.match(k_lower)
            ):
                tex_refs.setdefault(v_target, []).append((sec_name, k_orig, k_lower))

        if hashes:
            sec_hashes[sec_name] = hashes
        if mfi is not None:
            sec_mfi[sec_name] = mfi
        if last_hash and last_slots:
            for t_key, t_res in last_slots.items():
                slot_overrides[t_key].append((t_res, last_hash, mfi))

    return {
        "sec_hashes": sec_hashes,
        "sec_mfi": sec_mfi,
        "run_callers": run_callers,
        "buf_refs": buf_refs,
        "tex_refs": tex_refs,
        "slot_overrides": slot_overrides,
    }


def _find_first_node_editor_space(context):
    # Find a NODE_EDITOR area in the current screen and return its space.
    screen = context.window.screen
    for area in screen.areas:
        if area.type != "NODE_EDITOR":
            continue
        for space in area.spaces:
            if space.type == "NODE_EDITOR":
                return space
    return None


def _create_asset_nodes(op, tree):
    asset_blocks = getattr(text_data_block, "_asset_text_blocks", set())
    x = 0
    y = 0
    y_step = -80
    y_socket_step = -22
    created_count = 0

    for text_name in list(asset_blocks):
        text = bpy.data.texts.get(text_name)
        if text is None:
            continue

        # 안전하게 텍스트 내용을 얻기
        try:
            content = "\n".join([ln.body for ln in text.lines])
        except Exception:
            content = text.as_string() if hasattr(text, "as_string") else ""

        try:
            data = json.loads(content)
        except Exception:
            continue

        for comp in data:
            name = comp.get("component_name", "")
            node = tree.nodes.new("EVBH_AssetSlotNode")
            node.name = name
            try:
                node.label = name
            except Exception:
                pass
            socket_count = 0

            name_map = {
                "position_vb": "Position",
                "blend_vb": "Blend",
                "texcoord_vb": "Texcoord",
            }
            for key in ("position_vb", "blend_vb", "texcoord_vb"):
                hint_val = comp.get(key, "")
                if hint_val is None:
                    hint_val = ""

                if key != "position_vb" and not hint_val:
                    continue

                display = name_map.get(key, key)
                socket_type = (
                    "EVBH_PositionSocket"
                    if key == "position_vb"
                    else (
                        "EVBH_BlendSocket"
                        if key == "blend_vb"
                        else "EVBH_TexcoordSocket"
                    )
                )
                sock = node.inputs.new(socket_type, display)
                socket_count += 1
                try:
                    sock.evbh_hash = str(hint_val)
                except Exception:
                    pass

            classifications = comp.get("object_classifications", [])
            for c in classifications:
                socket_name = f"IB_{c}"
                sock = node.inputs.new("EVBH_IBSocket", socket_name)
                socket_count += 1
                ib_hint = comp.get("ib", "")
                if ib_hint is None:
                    ib_hint = ""
                try:
                    sock.evbh_hash = str(ib_hint)
                    sock.evbh_classification = str(c)
                except Exception:
                    pass

            socket_count += _create_asset_texture_sockets(node, comp)

            node.location = (x, y)
            y += y_step + socket_count * y_socket_step
            created_count += 1

    op.report({"INFO"}, f"생성된 에셋 노드 수: {created_count}")


def _create_asset_texture_sockets(node, comp):
    texture_count = 0

    classifications = comp.get("object_classifications", []) or []
    texture_hashes = comp.get("texture_hashes", []) or []

    try:
        show_tex = getattr(bpy.context.scene, "evbh_show_texture_sockets", True)
    except Exception:
        show_tex = True

    saved_list = None
    if not show_tex:
        try:
            saved_list = json.loads(getattr(node, "evbh_saved_texture_sockets", "[]"))
        except Exception:
            saved_list = []

    for idx, classification in enumerate(classifications):
        try:
            textures = texture_hashes[idx] or []
        except Exception:
            textures = []

        for tex in textures:
            if not tex:
                continue

            # 기대형태: [name, ext, hash] 또는 dict
            if isinstance(tex, (list, tuple)) and len(tex) >= 3:
                tex_name = str(tex[0])
                hv = tex[2]
            elif isinstance(tex, dict):
                tex_name = tex.get("name") or tex.get("type") or "Texture"
                hv = tex.get("hash")
            else:
                continue

            socket_label = f"IB_{classification}_{tex_name}"

            if not show_tex:
                saved_list.append(
                    {
                        "is_output": False,
                        "name": socket_label,
                        "hash": str(hv) if hv else None,
                        "classification": str(classification) if classification else None,
                    }
                )
                continue

            in_sock = node.inputs.new("EVBH_TextureSocket", socket_label)
            texture_count += 1
            if hv:
                in_sock.evbh_hash = str(hv)
            in_sock.evbh_classification = str(classification)

    if not show_tex and saved_list is not None:
        node.evbh_saved_texture_sockets = json.dumps(saved_list)

    return texture_count, skipped_missing


def _create_mod_nodes(op, tree):
    mod_blocks = getattr(text_data_block, "_mod_text_blocks", set())

    x = -350
    y = 0
    y_step = -80
    y_socket_step = -22
    created_count = 0
    skipped_missing = 0

    try:
        mod_path = getattr(bpy.context.scene, "evbh_current_mod_path", "") or getattr(
            bpy.context.scene, "evbh_mod_path", ""
        )
    except Exception:
        mod_path = ""
    dir_cache = {}

    # 에셋(hash.json) 데이터를 미리 수집하여 해시값 보정에 사용
    asset_blocks = getattr(text_data_block, "_asset_text_blocks", set())
    all_components = []
    for t_name in list(asset_blocks):
        t = bpy.data.texts.get(t_name)
        if not t: continue
        try:
            content = "\n".join([ln.body for ln in t.lines])
        except Exception:
            content = t.as_string() if hasattr(t, "as_string") else ""
        try:
            data = json.loads(content)
            if isinstance(data, list):
                all_components.extend(data)
        except Exception:
            pass

    # 해시 -> 컴포넌트 O(1) 조회 테이블 사전 구축
    search_keys = ("position_vb", "blend_vb", "texcoord_vb", "ib", "draw_vb")
    hash_to_comp = {}
    for comp in all_components:
        for k in search_keys:
            hv = comp.get(k)
            if hv and hv not in hash_to_comp:
                hash_to_comp[hv] = comp

    def _resolve_real_hash(found_hash, target_key, match_first_index=None):
        if not found_hash or not target_key:
            return found_hash, None

        comp = hash_to_comp.get(found_hash)
        if comp is None:
            return found_hash, None

        res = comp.get(target_key)
        res_hash = str(res) if res else found_hash

        classification = None
        idx_pos = 0
        if match_first_index is not None:
            try:
                mfi_val = int(match_first_index)
                idxs = comp.get("object_indexes", [])
                clsfs = comp.get("object_classifications", [])
                if mfi_val in idxs:
                    idx_pos = idxs.index(mfi_val)
                    if idx_pos < len(clsfs):
                        classification = clsfs[idx_pos]
            except ValueError:
                pass

        # target_key가 텍스처 타입인 경우 texture_hashes 참조
        if target_key not in search_keys:
            tex_hashes = comp.get("texture_hashes", [])
            if idx_pos < len(tex_hashes):
                textures = tex_hashes[idx_pos]
                if textures:
                    tk_lower = target_key.lower()
                    for tex in textures:
                        if isinstance(tex, (list, tuple)) and len(tex) >= 3:
                            if str(tex[0]).lower() == tk_lower:
                                return str(tex[2]), classification
                        elif isinstance(tex, dict):
                            tex_name = tex.get("name") or tex.get("type")
                            if tex_name and str(tex_name).lower() == tk_lower:
                                return str(tex.get("hash")), classification
            return found_hash, classification

        return res_hash, classification

    # mod_blocks에서 각 ini 를 읽어서 노드로 생성
    # 섹션 단위로 분리( [section] )하고 Resource로 시작하는 섹션에서 소켓 생성
    for text_name in list(mod_blocks):
        text = bpy.data.texts.get(text_name)
        if text is None:
            continue

        try:
            content = "\n".join([ln.body for ln in text.lines])
        except Exception:
            content = text.as_string() if hasattr(text, "as_string") else ""

        # 섹션 파싱 및 단일 패스 인덱스 구축
        order, sections = parse_ini(content)
        ini_idx = _build_ini_index(sections)
        sec_hashes = ini_idx["sec_hashes"]
        sec_mfi = ini_idx["sec_mfi"]
        run_callers = ini_idx["run_callers"]
        buf_refs = ini_idx["buf_refs"]
        slot_overrides = ini_idx["slot_overrides"]

        # ini 파일 하나당 노드 하나 생성
        node = tree.nodes.new("EVBH_ModFileNode")
        node.name = text_name
        try:
            node.label = text_name
        except Exception:
            pass

        socket_count = 0

        def _find_hash_and_mfi_recursive(start_sec, visited=None):
            if visited is None:
                visited = set()
            if start_sec in visited:
                return None, None
            visited.add(start_sec)

            own_mfi = sec_mfi.get(start_sec)
            direct = sec_hashes.get(start_sec)
            if direct:
                return direct[0], own_mfi

            for caller in run_callers.get(start_sec.lower(), ()):
                if caller == start_sec:
                    continue
                hv2, mfi2 = _find_hash_and_mfi_recursive(caller, visited)
                if hv2:
                    return hv2, (own_mfi if own_mfi is not None else mfi2)
            return None, None

        def _find_all_hashes_recursive(start_sec, visited=None):
            if visited is None:
                visited = set()
            if start_sec in visited:
                return []
            visited.add(start_sec)

            results = list(sec_hashes.get(start_sec, ()))
            for caller in run_callers.get(start_sec.lower(), ()):
                if caller == start_sec:
                    continue
                results.extend(_find_all_hashes_recursive(caller, visited))
            return results

        for sec_name, lines in sections.items():
            # Resource로 시작하는 섹션을 대상으로 함 (대소문자 무시)
            if not sec_name.lower().startswith("resource"):
                continue

            # 섹션 내부에서 filename, type 를 찾음
            filename = None
            type_token = None
            for ln in lines:
                m = _KV_RE.match(ln)
                if not m:
                    continue
                k = m.group("k").strip().lower()
                v = _COMMENT_SPLIT_RE.split(m.group("v").strip(), 1)[0].strip()
                if k == "filename":
                    filename = v.strip('"')
                elif k == "type":
                    type_token = v

            # type = Buffer 조건 (대소문자 무시) 및 실제 파일 존재 여부 검사
            if (type_token or "").lower() != "buffer":
                continue
            if not filename:
                continue
            if mod_path and not ib_merger.resolve_mod_file(
                mod_path, text_name, filename, dir_cache
            ):
                skipped_missing += 1
                continue

            # 소켓 라벨은 filename 이나 섹션 이름
            socket_label = filename or sec_name

            # 역참조 인덱스에서 현재 섹션을 참조하는 버퍼 슬롯 검색
            hash_val = None
            socket_type = None
            target_key = None
            classification = None
            sec_lower = sec_name.lower()

            for other_name, k_lower in buf_refs.get(sec_lower, ()):
                if other_name == sec_name:
                    continue
                socket_type, target_key = _BUF_SLOT_MAP[k_lower]
                section_hash, mfi = _find_hash_and_mfi_recursive(other_name)
                if section_hash:
                    hash_val, classification = _resolve_real_hash(
                        section_hash, target_key, mfi
                    )
                break

            if socket_type is None:
                # 이름 기반으로 타입 추정 (Shapekey 등으로 직접 vb0 할당이 안된 경우)
                name_lower = (filename or sec_name).lower()
                if "position" in name_lower or "vb0" in name_lower:
                    socket_type = "EVBH_PositionSocket"
                    target_key = "position_vb"
                elif "blend" in name_lower or "vb2" in name_lower:
                    socket_type = "EVBH_BlendSocket"
                    target_key = "blend_vb"
                elif "texcoord" in name_lower or "vb1" in name_lower:
                    socket_type = "EVBH_TexcoordSocket"
                    target_key = "texcoord_vb"
                elif name_lower.endswith(".ib") or "ib" in name_lower.split("\\")[-1].split("/")[-1]:
                    socket_type = "EVBH_IBSocket"
                    target_key = "ib"

            if socket_type and not hash_val:
                # 못 찾은 경우, 사전 구축된 slot_overrides 인덱스에서 유사 리소스의 해시 차용
                for t_res_lower, t_hash, mfi in slot_overrides.get(target_key, ()):
                    if t_res_lower in sec_lower or sec_lower in t_res_lower:
                        h, cls = _resolve_real_hash(t_hash, target_key, mfi)
                        if h:
                            hash_val = h
                        if cls:
                            classification = cls
                        break

            # 특수 포맷 호환(SkeletonMerge / CS 스키닝): 형제 버퍼에서 해시 역추론
            if socket_type and not hash_val:
                h, cls = special_compat.infer_hash_from_sibling_buffers(
                    sec_name, target_key, slot_overrides, _resolve_real_hash
                )
                if h:
                    hash_val = h
                if cls:
                    classification = cls

            if socket_type is None:
                continue

            out_sock = node.outputs.new(socket_type, socket_label)
            socket_count += 1
            if hash_val:
                out_sock.evbh_hash = str(hash_val)
            if classification:
                out_sock.evbh_classification = str(classification)

        # 모드 노드에 모드 텍스처 소켓 추가
        tex_added, tex_skipped = _create_mod_texture_sockets(
            node,
            sections,
            ini_idx,
            _resolve_real_hash,
            _find_all_hashes_recursive,
            mod_path=mod_path,
            text_name=text_name,
            dir_cache=dir_cache,
        )
        socket_count += tex_added
        skipped_missing += tex_skipped

        if socket_count == 0:
            tree.nodes.remove(node)
            continue

        node.location = (x, y)
        y += y_step + socket_count * y_socket_step
        created_count += 1

    msg = f"생성된 모드 노드 수: {created_count}"
    if skipped_missing:
        msg += f" (미존재 파일 슬롯 {skipped_missing}개 제외)"
    op.report({"INFO"}, msg)


def _create_mod_texture_sockets(
    node,
    sections,
    ini_idx,
    _resolve_real_hash,
    _find_all_hashes_recursive,
    mod_path="",
    text_name="",
    dir_cache=None,
):
    texture_count = 0
    skipped_missing = 0
    if dir_cache is None:
        dir_cache = {}
    tex_refs = ini_idx["tex_refs"]
    sec_hashes = ini_idx["sec_hashes"]
    sec_mfi = ini_idx["sec_mfi"]

    try:
        show_tex = getattr(bpy.context.scene, "evbh_show_texture_sockets", True)
    except Exception:
        show_tex = True

    saved_list = None
    if not show_tex:
        try:
            saved_list = json.loads(getattr(node, "evbh_saved_texture_sockets", "[]"))
        except Exception:
            saved_list = []

    for sec_name, lines in sections.items():
        # Resource로 시작하는 섹션을 대상으로 함 (대소문자 무시)
        sec_lower = sec_name.lower()
        if not sec_lower.startswith("resource"):
            continue

        # type= 또는 format= 구문이 있으면 건너뜀
        if any(_TYPE_RE.match(ln) or _FORMAT_RE.match(ln) for ln in lines):
            continue

        # 섹션 내부에서 filename 추출
        filename = None
        for ln in lines:
            m = _KV_RE.match(ln)
            if not m:
                continue
            if m.group("k").strip().lower() == "filename":
                v = _COMMENT_SPLIT_RE.split(m.group("v").strip(), 1)[0].strip()
                filename = v.strip('"')

        # 텍스처 확장자 조건 및 실제 파일 존재 여부 검사
        if not (filename and filename.lower().endswith((".dds", ".jpg", ".png"))):
            continue
        if mod_path and not ib_merger.resolve_mod_file(
            mod_path, text_name, filename, dir_cache
        ):
            skipped_missing += 1
            continue

        # 소켓 라벨은 filename 이나 섹션 이름
        socket_label = filename or sec_name

        hash_val = None
        classifications = set()
        all_hashes = set()

        # 이름이나 파일명에서 텍스처 타입 힌트 유추
        fallback_tex_type = None
        if "diffuse" in sec_lower:
            fallback_tex_type = "Diffuse"
        elif "normal" in sec_lower:
            fallback_tex_type = "NormalMap"
        elif "light" in sec_lower:
            fallback_tex_type = "LightMap"
        elif "material" in sec_lower:
            fallback_tex_type = "MaterialMap"
        elif filename:
            fn_lower = filename.lower()
            if "diffuse" in fn_lower:
                fallback_tex_type = "Diffuse"
            elif "normal" in fn_lower:
                fallback_tex_type = "NormalMap"
            elif "light" in fn_lower:
                fallback_tex_type = "LightMap"
            elif "material" in fn_lower:
                fallback_tex_type = "MaterialMap"

        seen_others = set()
        for other_name, k_orig, k_lower in tex_refs.get(sec_lower, ()):
            if other_name == sec_name or other_name in seen_others:
                continue
            seen_others.add(other_name)

            mfi = sec_mfi.get(other_name)
            found_hash = None
            found_cls = None

            # 1. this = ResourceA
            if k_lower == "this":
                direct = sec_hashes.get(other_name)
                if direct:
                    found_hash = direct[0]
                    _, found_cls = _resolve_real_hash(found_hash, "ib", mfi)

            # 2. Resource\...\Diffuse = ref ResourceA
            elif k_lower.startswith("resource\\"):
                tex_type = k_orig.split("\\")[-1]
                for section_hash in _find_all_hashes_recursive(other_name):
                    h, cls = _resolve_real_hash(section_hash, tex_type, mfi)
                    if h:
                        if hash_val is None:
                            hash_val = h
                        all_hashes.add(h)
                    if cls:
                        classifications.add(cls)

            # 3. ps-t3 = ResourceA
            elif _PS_T_RE.match(k_lower):
                for section_hash in _find_all_hashes_recursive(other_name):
                    if fallback_tex_type:
                        h, cls = _resolve_real_hash(section_hash, fallback_tex_type, mfi)
                    else:
                        _, cls = _resolve_real_hash(section_hash, "ib", mfi)
                        h = section_hash
                    if h:
                        if hash_val is None:
                            hash_val = h
                        all_hashes.add(h)
                    if cls:
                        classifications.add(cls)

            if found_hash:
                if hash_val is None:
                    hash_val = found_hash
                all_hashes.add(found_hash)
            if found_cls:
                classifications.add(found_cls)

        classification = None
        if len(classifications) == 1:
            classification = classifications.pop()

        if not show_tex:
            saved_list.append(
                {
                    "is_output": True,
                    "name": socket_label,
                    "hash": str(hash_val) if hash_val else None,
                    "all_hashes": ",".join(all_hashes) if all_hashes else None,
                    "classification": str(classification) if classification else None,
                }
            )
            continue

        # 소켓 생성 (중복 방지)
        if socket_label in node.outputs:
            out_sock = node.outputs[socket_label]
        else:
            out_sock = node.outputs.new("EVBH_TextureSocket", socket_label)
            texture_count += 1

        if hash_val:
            out_sock.evbh_hash = str(hash_val)
        if all_hashes:
            out_sock.evbh_all_hashes = ",".join(all_hashes)
        if classification:
            out_sock.evbh_classification = str(classification)
        else:
            # If multiple classifications, we explicitly remove it so it links to all
            out_sock.evbh_classification = ""

    if not show_tex and saved_list is not None:
        node.evbh_saved_texture_sockets = json.dumps(saved_list)

    return texture_count, skipped_missing


def _create_result_node(tree):
    node = tree.nodes.new("EVBH_ResultNode")
    node.name = "Result"
    try:
        node.label = "Result"
    except Exception:
        pass
    node.location = (330, 0)


class EVBH_OT_create_new_tree(Operator):
    bl_idname = "evbh.create_new_tree"
    bl_label = "슬롯 매칭 시작하기"
    bl_description = "불러온 에셋/모드 파일로 슬롯 매칭을 시작합니다"

    name: StringProperty(name="Name", default="EVBH Graph")

    def execute(self, context):
        # 먼저 현재 화면에서 열려있는 EVBH_NodeTree 인스턴스들을 언링크하고 데이터블록에서 제거합니다.
        opened_groups = set()
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type != "NODE_EDITOR":
                    continue
                for space in area.spaces:
                    if getattr(space, "type", None) != "NODE_EDITOR":
                        continue
                    ng = getattr(space, "node_tree", None)
                    if ng is None:
                        continue
                    opened_groups.add(ng)
                    space.node_tree = None

        # 또한 context.area가 NODE_EDITOR이면 active도 언링크
        if context.area and context.area.type == "NODE_EDITOR":
            context.area.spaces.active.node_tree = None

        # 수집된 그룹을 데이터블록에서 제거
        for ng in list(opened_groups):
            if ng.name in bpy.data.node_groups:
                bpy.data.node_groups.remove(ng)

        # 노드트리 생성
        tree = bpy.data.node_groups.new(self.name, "EVBH_NodeTree")

        scene = context.scene
        scene.evbh_current_asset_path = getattr(scene, "evbh_asset_path", "") or ""
        scene.evbh_current_mod_path = getattr(scene, "evbh_mod_path", "") or ""

        # 현재 화면의 첫 번째 NODE_EDITOR 공간을 찾아 새 노드트리를 엽니다.
        space = _find_first_node_editor_space(context)
        if space is not None:
            space.node_tree = tree

        # 현재 활성 영역이 NODE_EDITOR이면 컨텍스트의 space_data도 업데이트
        if context.area and context.area.type == "NODE_EDITOR":
            context.area.spaces.active.node_tree = tree
        self.report({"INFO"}, f"노드 트리 생성: {tree.name}")

        # 노드 생성
        _create_asset_nodes(self, tree)
        _create_mod_nodes(self, tree)
        _create_result_node(tree)

        # 텍스처 토글 상태에 따라 텍스처 소켓 생성/제거
        if not getattr(bpy.context.scene, "evbh_show_texture_sockets", True):
            prep_properties.apply_texture_sockets_toggle(False)

        return {"FINISHED"}


classes = (EVBH_OT_create_new_tree,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
