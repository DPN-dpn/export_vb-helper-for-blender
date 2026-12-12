import bpy
from bpy.types import Operator
from .functions import ib_merger


def _relayout_node_tree(node_tree):
    """중간 단계(IB 병합 노드) 유무에 따라 노드 열 간격과 세로 위치를 정리합니다."""
    mod_nodes = []
    merge_nodes = []
    asset_nodes = []
    result_nodes = []

    for n in node_tree.nodes:
        bid = getattr(n.__class__, "bl_idname", "")
        if bid == "EVBH_ModFileNode":
            mod_nodes.append(n)
        elif bid == "EVBH_IBMergeNode":
            merge_nodes.append(n)
        elif bid == "EVBH_AssetSlotNode":
            asset_nodes.append(n)
        elif bid == "EVBH_ResultNode":
            result_nodes.append(n)

    has_middle = len(merge_nodes) > 0
    x_mod = -700 if has_middle else -350
    x_merge = -350
    x_asset = 0
    x_result = 330

    for n in mod_nodes:
        n.location.x = x_mod
    for n in asset_nodes:
        n.location.x = x_asset
    for n in result_nodes:
        n.location.x = x_result

    if merge_nodes:
        # 각 병합 노드가 연결된 대상 에셋 노드의 Y 위치 기준으로 위→아래 정렬
        def _target_sort_key(mn):
            out_sock = mn.outputs[0] if mn.outputs else None
            if out_sock and out_sock.links:
                to_node = out_sock.links[0].to_node
                to_sock = out_sock.links[0].to_socket
                sock_idx = 0
                if to_node and to_sock:
                    for idx, s in enumerate(to_node.inputs):
                        if s == to_sock:
                            sock_idx = idx
                            break
                    return (-to_node.location.y, sock_idx)
            return (1e9, 0)

        merge_nodes.sort(key=_target_sort_key)

        y_step = -90
        y_socket_step = -22
        cur_y = None
        for mn in merge_nodes:
            # 대상 에셋 노드의 Y에 최대한 맞추되, 이전 병합 노드와 겹치지 않게 아래로 밀어줌
            desired_y = 0
            out_sock = mn.outputs[0] if mn.outputs else None
            if out_sock and out_sock.links and out_sock.links[0].to_node:
                desired_y = out_sock.links[0].to_node.location.y
            if cur_y is None:
                placed_y = desired_y
            else:
                placed_y = min(desired_y, cur_y)

            mn.location = (x_merge, placed_y)
            cur_y = placed_y + y_step + len(mn.inputs) * y_socket_step


class EVBH_OT_auto_link(Operator):
    bl_idname = "evbh.auto_link"
    bl_label = "자동 연결"
    bl_description = "노드 트리를 자동으로 연결합니다"

    def execute(self, context):
        node_tree = (
            getattr(context.space_data, "node_tree", None)
            or getattr(context.area, "spaces", None)
            and getattr(context.area.spaces.active, "node_tree", None)
        )
        if node_tree is None:
            self.report({"WARNING"}, "No node tree open")
            return {"CANCELLED"}

        # 이전에 생성됐다가 링크 해제된 빈 IB 병합 노드 정리
        for n in list(node_tree.nodes):
            if getattr(n.__class__, "bl_idname", "") == "EVBH_IBMergeNode":
                has_in = any(s.is_linked for s in n.inputs)
                has_out = any(s.is_linked for s in n.outputs)
                if not has_in and not has_out:
                    node_tree.nodes.remove(n)

        # 노드 분류
        asset_nodes = [
            n
            for n in node_tree.nodes
            if getattr(n.__class__, "bl_idname", "") == "EVBH_AssetSlotNode"
        ]
        mod_nodes = [
            n
            for n in node_tree.nodes
            if getattr(n.__class__, "bl_idname", "") == "EVBH_ModFileNode"
        ]
        result_node = next(
            (
                n
                for n in node_tree.nodes
                if getattr(n.__class__, "bl_idname", "") == "EVBH_ResultNode"
            ),
            None,
        )

        links_created = 0
        merge_nodes_created = 0
        assets_with_links = set()

        # (소켓 타입, 해시) 기준 O(1) 조회 인덱스 및 기존 링크 집합 구축
        mod_socket_index = {}
        for m in mod_nodes:
            for out in m.outputs:
                out_type = getattr(out.__class__, "bl_idname", "")
                out_hash = getattr(out, "evbh_hash", "") or None
                if out_hash is None:
                    continue
                out_cls = getattr(out, "evbh_classification", "") or None
                if out_type == "EVBH_TextureSocket":
                    out_hashes = getattr(out, "evbh_all_hashes", "")
                    hash_list = (
                        [h for h in out_hashes.split(",") if h]
                        if out_hashes
                        else [str(out_hash)]
                    )
                else:
                    hash_list = [str(out_hash)]
                for h in hash_list:
                    mod_socket_index.setdefault((out_type, h), []).append(
                        (m, out, out_cls)
                    )

        existing_links = {(l.from_socket, l.to_socket) for l in node_tree.links}
        mod_path = getattr(context.scene, "evbh_current_mod_path", "") or ""
        dir_cache = {}
        ini_meta_cache = {}

        # 1단계: IB 외의 소켓(Position, Blend, Texcoord, Texture) 먼저 연결
        for a in asset_nodes:
            asset_had_link = False
            for inp in list(a.inputs):
                inp_type = getattr(inp.__class__, "bl_idname", "")
                if inp_type == "EVBH_IBSocket":
                    continue
                inp_hash = getattr(inp, "evbh_hash", "") or None
                if inp_hash is None or inp.is_linked:
                    continue
                inp_cls = getattr(inp, "evbh_classification", "") or None

                candidates = mod_socket_index.get((inp_type, str(inp_hash)))
                if not candidates:
                    continue

                for _m_node, out_sock, out_cls in candidates:
                    if inp_cls is not None and out_cls is not None:
                        if str(inp_cls) != str(out_cls):
                            continue
                    if (out_sock, inp) in existing_links:
                        continue
                    try:
                        node_tree.links.new(out_sock, inp)
                        existing_links.add((out_sock, inp))
                        links_created += 1
                        asset_had_link = True
                    except Exception:
                        pass
                    break

            if asset_had_link:
                assets_with_links.add(a)

        # 2단계: IB 소켓 연결 (ini 순서 참고 + Position .buf 정점 수 교차 검증 + 다중 IB 시 병합 노드 자동 생성)
        for a in asset_nodes:
            # 연결된 Position 버퍼로부터 정점 수 계산
            vertex_count = None
            for inp in a.inputs:
                if getattr(inp.__class__, "bl_idname", "") == "EVBH_PositionSocket" and inp.links:
                    from_node = inp.links[0].from_node
                    from_sock = inp.links[0].from_socket
                    if from_node and from_sock:
                        vertex_count = ib_merger.get_position_vertex_count(
                            bpy.data.texts,
                            mod_path,
                            from_node.name,
                            from_sock.name,
                            dir_cache,
                            ini_meta_cache,
                        )
                    break

            asset_had_link = a in assets_with_links
            for inp in list(a.inputs):
                inp_type = getattr(inp.__class__, "bl_idname", "")
                if inp_type != "EVBH_IBSocket":
                    continue
                inp_hash = getattr(inp, "evbh_hash", "") or None
                if inp_hash is None or inp.is_linked:
                    continue
                inp_cls = getattr(inp, "evbh_classification", "") or None

                raw_candidates = mod_socket_index.get((inp_type, str(inp_hash))) or []
                matched = []
                seen_socks = set()
                for m_node, out_sock, out_cls in raw_candidates:
                    if out_sock in seen_socks:
                        continue
                    if inp_cls is not None and out_cls is not None:
                        if str(inp_cls) != str(out_cls):
                            continue
                    seen_socks.add(out_sock)
                    matched.append((m_node, out_sock))

                if not matched:
                    continue

                # copy vb0 등 외부 버텍스 버퍼 스왑 구간에서만 쓰이는 IB는 자동 연결/병합에서 제외
                non_swapped = []
                for m_node, out_sock in matched:
                    meta = ib_merger.get_ini_meta_cached(
                        bpy.data.texts, m_node.name, ini_meta_cache
                    )
                    if not ib_merger.is_ib_vb_swapped(meta, out_sock.name):
                        non_swapped.append((m_node, out_sock))
                if non_swapped:
                    matched = non_swapped

                # .buf 정점 수로 IB 최대 인덱스 범위 교차 검증
                if vertex_count is not None and len(matched) > 0:
                    compat = []
                    for m_node, out_sock in matched:
                        meta = ib_merger.get_ini_meta_cached(
                            bpy.data.texts, m_node.name, ini_meta_cache
                        )
                        ib_fmt = ib_merger.get_ib_format(meta, out_sock.name)
                        ib_path = ib_merger.resolve_mod_file(
                            mod_path, m_node.name, out_sock.name, dir_cache
                        )
                        if ib_merger.is_ib_compatible_with_vcount(
                            ib_path, ib_fmt, vertex_count
                        ):
                            compat.append((m_node, out_sock))
                    if compat:
                        matched = compat

                # ini 내 실행 순서대로 정렬
                def _ini_sort_key(item_with_idx):
                    orig_idx, (m_node, out_sock) = item_with_idx
                    meta = ib_merger.get_ini_meta_cached(
                        bpy.data.texts, m_node.name, ini_meta_cache
                    )
                    pos = ib_merger.get_ib_order_key(meta, out_sock.name)
                    if pos is not None:
                        return (0, pos[0], pos[1], orig_idx)
                    return (1, 0, 0, orig_idx)

                matched = [
                    item
                    for _, item in sorted(enumerate(matched), key=_ini_sort_key)
                ]

                if len(matched) == 1:
                    _, out_sock = matched[0]
                    if (out_sock, inp) not in existing_links:
                        try:
                            node_tree.links.new(out_sock, inp)
                            existing_links.add((out_sock, inp))
                            links_created += 1
                            asset_had_link = True
                        except Exception:
                            pass
                else:
                    # 2개 이상 매칭되면 IB 병합 노드를 중간에 자동 생성
                    merge_node = node_tree.nodes.new("EVBH_IBMergeNode")
                    a_label = a.label or a.name
                    merge_node.label = f"IB 병합 ({a_label} {inp.name})"
                    merge_nodes_created += 1

                    for _, out_sock in matched:
                        target_in = next(
                            (s for s in merge_node.inputs if not s.is_linked), None
                        )
                        if target_in is None:
                            target_in = merge_node.inputs.new(
                                "EVBH_IBSocket", f"IB {len(merge_node.inputs) + 1}"
                            )
                        try:
                            node_tree.links.new(out_sock, target_in)
                            existing_links.add((out_sock, target_in))
                            links_created += 1
                        except Exception:
                            pass

                    # 병합 노드 출력 -> 에셋 IB 입력 연결
                    if merge_node.outputs:
                        m_out = merge_node.outputs[0]
                        try:
                            node_tree.links.new(m_out, inp)
                            existing_links.add((m_out, inp))
                            links_created += 1
                            asset_had_link = True
                        except Exception:
                            pass

            if asset_had_link:
                assets_with_links.add(a)

        # EVBH_ResultNode에 연결 (각 자산에 대해 Result 출력 -> EVBH_ResultNode의 비어있는 입력)
        if result_node:
            for a in assets_with_links:
                out_sock = next(
                    (
                        s
                        for s in a.outputs
                        if getattr(s.__class__, "bl_idname", "") == "EVBH_ResultSocket"
                    ),
                    None,
                )
                if out_sock is None:
                    continue
                target_in = next(
                    (s for s in result_node.inputs if not s.is_linked), None
                )
                if target_in is None:
                    try:
                        target_in = result_node.inputs.new(
                            "EVBH_ResultSocket", f"Data {len(result_node.inputs) + 1}"
                        )
                    except Exception:
                        continue
                if (out_sock, target_in) in existing_links:
                    continue
                try:
                    node_tree.links.new(out_sock, target_in)
                    existing_links.add((out_sock, target_in))
                except Exception:
                    pass

        # 중간 단계(IB 병합 노드)를 고려해 노드 간격 재정렬
        _relayout_node_tree(node_tree)

        msg = f"링크 생성: {links_created}, 결과 노드에 연결된 자산: {len(assets_with_links)}"
        if merge_nodes_created:
            msg += f", IB 병합 노드: {merge_nodes_created}"
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class EVBH_OT_unlink(Operator):
    bl_idname = "evbh.unlink"
    bl_label = "링크 해제"
    bl_description = "노드 트리의 모든 링크를 해제합니다"

    def execute(self, context):
        node_tree = (
            getattr(context.space_data, "node_tree", None)
            or getattr(context.area, "spaces", None)
            and getattr(context.area.spaces.active, "node_tree", None)
        )
        if node_tree is None:
            self.report({"WARNING"}, "No node tree open")
            return {"CANCELLED"}

        links_removed = len(node_tree.links)
        node_tree.links.clear()

        self.report({"INFO"}, f"링크 해제: {links_removed}개 링크가 제거되었습니다")
        return {"FINISHED"}


classes = (EVBH_OT_auto_link, EVBH_OT_unlink)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
