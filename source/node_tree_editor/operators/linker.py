import bpy
from bpy.types import Operator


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
                        (out, out_cls)
                    )

        existing_links = {(l.from_socket, l.to_socket) for l in node_tree.links}

        # 자산 노드의 입력 소켓을 모드 출력과 매칭하여 연결
        for a in asset_nodes:
            asset_had_link = False
            for inp in list(a.inputs):
                inp_type = getattr(inp.__class__, "bl_idname", "")
                inp_hash = getattr(inp, "evbh_hash", "") or None
                if inp_hash is None or inp.is_linked:
                    continue
                inp_cls = getattr(inp, "evbh_classification", "") or None

                candidates = mod_socket_index.get((inp_type, str(inp_hash)))
                if not candidates:
                    continue

                for out_sock, out_cls in candidates:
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
                    # 한 입력에 대해 하나만 연결
                    break

            if asset_had_link:
                assets_with_links.add(a)

        # EVBH_ResultNode에 연결 (각 자산에 대해 Result 출력 -> EVBH_ResultNode의 비어있는 입력)
        if result_node:
            for a in assets_with_links:
                # 자산의 Result 출력 찾기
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
                # 빈 입력 찾기 또는 새로 생성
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
                # 중복 링크 방지
                if (out_sock, target_in) in existing_links:
                    continue
                try:
                    node_tree.links.new(out_sock, target_in)
                    existing_links.add((out_sock, target_in))
                except Exception:
                    pass

        self.report(
            {"INFO"},
            f"링크 생성: {links_created}, 결과 노드에 연결된 자산: {len(assets_with_links)}",
        )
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
