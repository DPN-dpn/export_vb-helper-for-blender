import bpy
from bpy.types import Node
from bpy.props import StringProperty
import nodeitems_utils
from nodeitems_utils import NodeCategory, NodeItem


class EVBH_ModFileNode(Node):
    bl_idname = "EVBH_ModFileNode"
    bl_label = "Mod File"
    bl_icon = "MATCLOTH"
    bl_width_default = 200
    
    evbh_saved_texture_sockets: StringProperty(name="Saved Texture Sockets", default="[]")

    @classmethod
    def poll(cls, ntree):
        return True

    def init(self, context):
        self.use_custom_color = True
        self.color = (0.20, 0.17, 0.17)


class EVBH_IBMergeNode(Node):
    bl_idname = "EVBH_IBMergeNode"
    bl_label = "IB 병합"
    bl_icon = "LINKED"
    bl_width_default = 180

    @classmethod
    def poll(cls, ntree):
        return getattr(ntree, "bl_idname", "") == "EVBH_NodeTree"

    def init(self, context):
        self.inputs.new("EVBH_IBSocket", "IB 1")
        self.outputs.new("EVBH_IBSocket", "IB")
        self.use_custom_color = True
        self.color = (0.14, 0.22, 0.28)

    def update(self):
        # 비어있는 중간 입력 소켓 제거 (마지막 소켓은 항상 1개 유지)
        for i in range(len(self.inputs) - 1, -1, -1):
            socket = self.inputs[i]
            if not socket.is_linked and len(self.inputs) > 1:
                if i != len(self.inputs) - 1:
                    self.inputs.remove(socket)

        if self.inputs and self.inputs[-1].is_linked:
            self.inputs.new("EVBH_IBSocket", f"IB {len(self.inputs) + 1}")

        for i, socket in enumerate(self.inputs):
            socket.name = f"IB {i + 1}"

    def draw_buttons(self, context, layout):
        linked_cnt = sum(1 for s in self.inputs if s.is_linked)
        layout.label(text=f"연결된 IB: {linked_cnt}개")


class EVBH_AssetSlotNode(Node):
    bl_idname = "EVBH_AssetSlotNode"
    bl_label = ""
    bl_icon = "RNA"
    bl_width_default = 180
    
    evbh_saved_texture_sockets: StringProperty(name="Saved Texture Sockets", default="[]")

    @classmethod
    def poll(cls, ntree):
        return True

    def init(self, context):
        self.outputs.new("EVBH_ResultSocket", "Result")
        self.use_custom_color = True
        self.color = (0.17, 0.17, 0.20)

    def update(self):
        out = self.outputs[0] if self.outputs else None
        if not out:
            return
        links = out.links[:]
        if len(links) > 1:
            for link in links[1:]:
                try:
                    self.id_data.links.remove(link)
                except Exception:
                    pass


class EVBH_ResultNode(Node):
    bl_idname = "EVBH_ResultNode"
    bl_label = "Result"
    bl_icon = "GROUP"
    bl_width_default = 160
    bl_height_default = 120

    @classmethod
    def poll(cls, ntree):
        return True

    def init(self, context):
        self.inputs.new("EVBH_ResultSocket", "Result")
        self.use_custom_color = True
        self.color = (0.10, 0.10, 0.10)

    def update(self):
        for i in range(len(self.inputs) - 1, -1, -1):
            socket = self.inputs[i]
            if not socket.is_linked and len(self.inputs) > 1:
                if i != len(self.inputs) - 1:
                    self.inputs.remove(socket)

        if self.inputs[-1].is_linked:
            new_socket = self.inputs.new("EVBH_ResultSocket", f"Data {len(self.inputs) + 1}")

        for i, socket in enumerate(self.inputs):
            socket.name = f"Data {i + 1}"

    def draw_buttons(self, context, layout):
        col = layout.column(align=True)
        col.enabled = any(socket.is_linked for socket in self.inputs)
        col.operator("evbh.export_mod", text="내보내기", icon="EXPORT")


class EVBH_NodeCategory(NodeCategory):
    @classmethod
    def poll(cls, context):
        return getattr(context.space_data, "tree_type", None) == "EVBH_NodeTree"


node_categories = [
    EVBH_NodeCategory(
        "EVBH_UTIL",
        "유틸리티",
        items=[
            NodeItem("EVBH_IBMergeNode"),
        ],
    ),
]


classes = (
    EVBH_ModFileNode,
    EVBH_IBMergeNode,
    EVBH_AssetSlotNode,
    EVBH_ResultNode,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    try:
        nodeitems_utils.register_node_categories("EVBH_NODES", node_categories)
    except Exception:
        pass


def unregister():
    try:
        nodeitems_utils.unregister_node_categories("EVBH_NODES")
    except Exception:
        pass
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
