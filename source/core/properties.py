import bpy
from bpy.props import StringProperty, BoolProperty
from ..node_tree_editor.tree import EVBH_NodeTree


def prop_update(self, context):
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "NODE_EDITOR":
                area.tag_redraw()


def _toggle_texture_sockets(self, context):
    show = getattr(context.scene, "evbh_show_texture_sockets", True)
    apply_texture_sockets_toggle(show)


def apply_texture_sockets_toggle(show: bool):
    key = "_evbh_saved_texture_sockets"

    for ng in bpy.data.node_groups:
        if getattr(ng, "bl_idname", "") != EVBH_NodeTree.bl_idname:
            continue
        for node in ng.nodes:
            if not show:
                saved = []
                for s in list(node.inputs):
                    if getattr(s.__class__, "bl_idname", "") == "EVBH_TextureSocket":
                        saved.append(
                            {
                                "is_output": False,
                                "name": s.name,
                                "hash": getattr(s, "evbh_hash", "") or None,
                                "classification": getattr(s, "evbh_classification", "") or None,
                                "all_hashes": getattr(s, "evbh_all_hashes", "") or None,
                            }
                        )
                        try:
                            node.inputs.remove(s)
                        except Exception:
                            pass
                for s in list(node.outputs):
                    if getattr(s.__class__, "bl_idname", "") == "EVBH_TextureSocket":
                        saved.append(
                            {
                                "is_output": True,
                                "name": s.name,
                                "hash": getattr(s, "evbh_hash", "") or None,
                                "classification": getattr(s, "evbh_classification", "") or None,
                                "all_hashes": getattr(s, "evbh_all_hashes", "") or None,
                            }
                        )
                        try:
                            node.outputs.remove(s)
                        except Exception:
                            pass
                if saved:
                    import json
                    try:
                        node.evbh_saved_texture_sockets = json.dumps(saved)
                    except Exception:
                        pass
            else:
                import json
                try:
                    saved = json.loads(getattr(node, "evbh_saved_texture_sockets", "[]"))
                except Exception:
                    saved = []
                if saved:
                    for info in saved:
                        try:
                            if info.get("is_output"):
                                new_sock = node.outputs.new(
                                    "EVBH_TextureSocket", info.get("name", "Texture")
                                )
                            else:
                                new_sock = node.inputs.new(
                                    "EVBH_TextureSocket", info.get("name", "Texture")
                                )
                            if new_sock is not None:
                                if info.get("hash") is not None:
                                    try:
                                        new_sock.evbh_hash = str(info.get("hash"))
                                    except Exception:
                                        pass
                                if info.get("classification") is not None:
                                    try:
                                        new_sock.evbh_classification = str(info.get("classification"))
                                    except Exception:
                                        pass
                                if info.get("all_hashes") is not None:
                                    try:
                                        new_sock.evbh_all_hashes = str(info.get("all_hashes"))
                                    except Exception:
                                        pass
                        except Exception:
                            pass
                    try:
                        node.evbh_saved_texture_sockets = "[]"
                    except Exception:
                        pass

    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "NODE_EDITOR":
                area.tag_redraw()


def register():
    bpy.types.Scene.evbh_asset_path = StringProperty(
        name="에셋", default="", subtype="FILE_PATH", update=prop_update
    )
    bpy.types.Scene.evbh_mod_path = StringProperty(
        name="모드", default="", subtype="DIR_PATH", update=prop_update
    )
    bpy.types.Scene.evbh_current_asset_path = StringProperty(
        name="현재 에셋", default="", subtype="FILE_PATH"
    )
    bpy.types.Scene.evbh_current_mod_path = StringProperty(
        name="현재 모드", default="", subtype="DIR_PATH"
    )
    bpy.types.Scene.evbh_export_path = StringProperty(
        name="내보내기 폴더", default="", subtype="DIR_PATH"
    )
    bpy.types.Scene.evbh_show_texture_sockets = BoolProperty(
        name="텍스처 소켓 표시", default=True, update=_toggle_texture_sockets
    )


def unregister():
    del bpy.types.Scene.evbh_show_texture_sockets
    del bpy.types.Scene.evbh_export_path
    del bpy.types.Scene.evbh_current_mod_path
    del bpy.types.Scene.evbh_current_asset_path
    del bpy.types.Scene.evbh_mod_path
    del bpy.types.Scene.evbh_asset_path
