from __future__ import annotations

from openai import NoneType
from config import enable_ai_text, enable_ai
from pathlib import Path
from langchain_core.load import dumps, loads
from langchain_core.messages import convert_to_messages
from context_db import (
    save_store_context,
    list_store_contexts,
    load_store_context_by_id,
    delete_store_context,
    rename_store_context,
    clear_temp_contexts,
    list_temp_contexts,
    delete_temp_context,
    rename_temp_context,
    save_temp_context,
)
from llm_agent import (
    Agent_class,
    list_ai_models,
    supports_web_search,
    supports_thinking,
    supports_vision,
    set_active_context_id,
)
from PySide6.QtCore import QFile, QIODevice, Qt, QThread, Signal,QSize
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QMainWindow,
    QLineEdit,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QTextEdit,
    QComboBox,
    QCheckBox,
    QMessageBox,
    QInputDialog,
    QDialog, 
    QDialogButtonBox, 
    QVBoxLayout,
    QTableWidgetItem,
    QFileDialog,
    QPlainTextEdit
)


UI_PATH = Path(__file__).resolve().parent / "mainwindow.ui"
SAVE_STORE_UI_PATH = Path(__file__).resolve().parent / "SaveStoreDialog.ui"


def _content_to_text(content) -> str:
    """把消息内容（str 或多模态 list）转成纯文本；图片块用 [图片] 占位。

    用于存档摘要 / 预览等纯文本场景，避免把超长 base64 直接打印出来。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                btype = block.get("type")
                if btype == "text":
                    parts.append(str(block.get("text", "")))
                elif btype == "image_url":
                    parts.append("[图片]")
                else:
                    parts.append("[附件]")
            else:
                parts.append(str(block))
        return " ".join(p for p in parts if p)
    return str(content)


def _content_to_html(content) -> str:
    """把消息内容转成聊天区 HTML；图片块渲染为 <img>，文本做转义。"""
    from html import escape

    def esc(text: str) -> str:
        return escape(str(text)).replace("\n", "<br>")

    if isinstance(content, str):
        return esc(content)
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                parts.append(esc(block))
                continue
            btype = block.get("type")
            if btype == "text":
                parts.append(esc(block.get("text", "")))
            elif btype == "image_url":
                url = (block.get("image_url") or {}).get("url", "")
                if url:
                    parts.append(f'<img src="{url}" width="200">')
        return "<br>".join(p for p in parts if p)
    return esc(content)


class AgentWorker(QThread):
    """在后台线程运行 agent，避免阻塞 UI 主线程。

    - stream 模式：逐个 token 通过 token 信号发回主线程；工具状态走 tool_status
    - invoke 模式：完整回复通过 result_ready 信号发回
    - 出错通过 failed 信号发回；无论成功失败最后都发 done
    """

    token = Signal(str)          # 流式：单个 token
    tool_status = Signal(str)    # 流式：工具调用/返回摘要（仅展示）
    result_ready = Signal(str)   # 非流式：完整回复
    failed = Signal(str)         # 出错信息
    done = Signal()              # 结束（成功或失败都会发）

    def __init__(self, agent, text: str, stream_mode: bool, images=None, parent=None):
        super().__init__(parent)
        self._agent = agent
        self._text = text
        self._stream_mode = stream_mode
        self._images = images

    def run(self):
        try:
            if self._stream_mode:
                from llm_agent import ToolStatusEvent
                for item in self._agent.stream(self._text, self._images):
                    if isinstance(item, ToolStatusEvent):
                        self.tool_status.emit(item.text)
                    else:
                        self.token.emit(item)
            else:
                reply = self._agent.invoke(self._text, self._images)
                self.result_ready.emit(reply or "")
        except Exception as e:
            import traceback
            traceback.print_exc()
            detail = str(e) or repr(e)
            self.failed.emit(f"{type(e).__name__}: {detail}")
        finally:
            self.done.emit()


class SaveStoreDialog(QDialog):
    """通过 QUiLoader 加载 SaveStoreDialog.ui；业务逻辑后续补全。"""

    def __init__(self, messages, parent=None, ui_path: str | Path | None = None,
                 default_name: str = "",*,mode = "add_mode"):
        super().__init__(parent)
        self.mode = mode
        self._messages = list(messages or [])
        self._load_ui(ui_path or SAVE_STORE_UI_PATH)
        self._bind_widgets()
        self.last_choose_start = -1
        self.last_choose_end = -1
        self.messageTable.itemChanged.connect(self._on_item_changed)
        self.pushButtonSlcAll.clicked.connect(self._select_all)
        self._load_messages()
        # 默认名字用当前选中的存档名，重名保存时会直接覆盖
        if default_name:
            self.storeNameEdit.setText(default_name)
        # 编辑模式：table 来源是数据库里的记录，仅标题不同，其余逻辑与新增一致
        if mode == "edit_mode":
            self.setWindowTitle("编辑存档")
            self.titleLabel.setText("编辑存档")
        #self._table_init()
    
    def _select_all(self):
        table = self.messageTable
        if table.rowCount() == 0:
            return
        item_s = table.item(0, 0)
        item_s.setCheckState(Qt.CheckState.Checked)
        item_e = table.item(table.rowCount() - 1, 1)
        item_e.setCheckState(Qt.CheckState.Checked)


    def _load_messages(self):
        # add：table 来源是当前 chatview 的对话；edit：来源是数据库里已记录的内容
        if self.mode == "edit_mode":
            self._load_messages_edit()
        else:
            self._load_messages_add()

    def _load_messages_add(self):
        """新增模式：把当前对话（chatview 内容）铺进表格。"""
        for idx, msg in enumerate(self._messages):
            if msg.type == "system":
                continue
            self._append_message_row(idx, msg)

    def _load_messages_edit(self):
        """编辑模式：把数据库里已记录的存档内容铺进表格。"""
        for idx, msg in enumerate(self._messages):
            if msg.type == "system":
                continue
            self._append_message_row(idx, msg)

    def _append_message_row(self, idx, msg):
        """把一条消息追加为表格一行：起点/终点勾选框 + 原始下标/类型/摘要。"""
        table = self.messageTable
        row = table.rowCount()
        table.insertRow(row)
        table.setItem(row, 2, QTableWidgetItem(str(idx)))
        table.setItem(row, 3, QTableWidgetItem(msg.type))
        summary = _content_to_text(msg.content).replace("\n", " ")[:50]
        table.setItem(row, 4, QTableWidgetItem(summary))
        for col in (0, 1):
            item = QTableWidgetItem()
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, idx)
            table.setItem(row, col, item)
            
            
    def _check_row(self,coloum:int):        
        table = self.messageTable
        for row in range(table.rowCount()):
            if table.item(row,coloum) is not None:
                item = table.item(row,coloum)
                if item.checkState() == Qt.CheckState.Checked:
                    return item.data(Qt.ItemDataRole.UserRole)
        return -1

    def _on_item_changed(self, item: QTableWidgetItem):
        table = self.messageTable
        col = item.column()
        if col not in (0, 1):
            return
        row = item.row()
        if row < 0:
            return
        if item.checkState() == Qt.CheckState.Checked:
            if col == 0:
                if self.last_choose_start not in (row, -1):
                    table.blockSignals(True)
                    self.messageTable.item(self.last_choose_start, 0).setCheckState(Qt.CheckState.Unchecked)
                    table.blockSignals(False)
                self.last_choose_start = row
            else:
                if self.last_choose_end not in (row, -1):
                    table.blockSignals(True)
                    self.messageTable.item(self.last_choose_end, 1).setCheckState(Qt.CheckState.Unchecked)
                    table.blockSignals(False)
                self.last_choose_end = row
        elif item.checkState() == Qt.CheckState.Unchecked:
            if col == 0:
                if self.last_choose_start == row:
                    self.last_choose_start = -1
            else:
                if self.last_choose_end == row:
                    self.last_choose_end = -1
        self._update_preview()

    def _update_preview(self):
        start = self._check_row(0)   # 原始消息下标，未选为 -1
        end = self._check_row(1)
        if start == -1 and end == -1:
            self.previewEdit.setText("")
            return
        lo = start if start != -1 else end
        hi = end if end != -1 else start
        if lo > hi:
            lo, hi = hi, lo
        role_map = {"human": "你", "ai": "AI", "system": "系统"}
        parts = []
        for msg in self._messages[lo:hi + 1]:
            role = role_map.get(msg.type, msg.type)
            parts.append(f"{role}: {_content_to_text(msg.content)}")
        self.previewEdit.setText("\n\n".join(parts))


    def _load_ui(self, ui_path: Path | str) -> None:
        ui_file = QFile(str(ui_path))
        if not ui_file.open(QIODevice.OpenModeFlag.ReadOnly):
            raise RuntimeError(f"无法打开 UI 文件: {ui_path}")
        loader = QUiLoader()
        # 不传 self 作为 parent：.ui 顶层是 QDialog，嵌套会导致外层尺寸变 0×0（窗口看不见）
        loaded = loader.load(ui_file)
        ui_file.close()
        if loaded is None:
            raise RuntimeError(f"UI 解析失败: {ui_path}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(loaded)
        # 尺寸/标题不会自动从被嵌套的 QDialog 传播上来，手动同步
        self.resize(loaded.size())
        if loaded.windowTitle():
            self.setWindowTitle(loaded.windowTitle())
    
    def _table_init(self):
        table = self.messageTable
        rows = table.rowCount()
        for row in range(rows):
            start_item = table.item(row, 0)
            start_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            start_item.setCheckState(Qt.CheckState.Unchecked)
            start_item.setData(Qt.ItemDataRole.UserRole, row)
            table.setItem(row, 0, start_item)
            end_item = table.item(row, 1)
            end_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            end_item.setCheckState(Qt.CheckState.Unchecked)
            end_item.setData(Qt.ItemDataRole.UserRole, row)

    def _if_has_choose(self):
        table = self.messageTable
        start = None
        end = None
        for row in range(table.rowCount()):
            item_s = table.item(row, 0)
            item_e = table.item(row, 1)
            if item_s is not None and item_s.checkState() == Qt.CheckState.Checked:
                start = item_s
            if item_e is not None and item_e.checkState() == Qt.CheckState.Checked:
                end = item_e
                
        if start is None or end is None:
            QMessageBox.warning(self, "警告", "请选择开始和结束时间")
            return False
        if start.data(Qt.ItemDataRole.UserRole) > end.data(Qt.ItemDataRole.UserRole):
            QMessageBox.warning(self, "警告", "开始时间不能大于结束时间")
            return False
        return True

    def _bind_widgets(self) -> None:
        from PySide6.QtWidgets import QLabel, QTableWidget, QDialogButtonBox
        bindings = {
            "titleLabel": QLabel,
            "storeNameEdit": QLineEdit,
            "descriptionEdit": QLineEdit,
            "hintLabel": QLabel,
            "messageTable": QTableWidget,
            "rangeLabel": QLabel,
            "previewEdit": QTextEdit,
            "buttonBox": QDialogButtonBox,
            "pushButtonSlcAll": QPushButton,
        }
        for name, widget_type in bindings.items():
            widget = self.findChild(widget_type, name)
            if widget is None:
                raise RuntimeError(f"SaveStoreDialog UI 中未找到控件: {name}")
            setattr(self, name, widget)
        self.buttonBox.accepted.connect(self._on_accept) # 绑定到QDialog的accept方法，对话框以「接受」结束
        self.buttonBox.rejected.connect(self.reject) # 绑定到QDialog的reject方法
    
    def _on_accept(self):
        name = self.storeNameEdit.text().strip()
        if not name:
            QMessageBox.warning(self, "警告", "请输入存储名称")
            return
        if not self._if_has_choose():
            #QMessageBox.warning(self, "警告", "请选择开始和结束时间")
            return
        self.record_in_db()
        self.accept()
    
    def record_in_db(self):
        start = self._check_row(0)          # 原始消息下标
        end = self._check_row(1)
        segment = self._messages[start:end + 1]
        segment.insert(0, self._messages[0])
        content = dumps(segment)
        name = self.storeNameEdit.text().strip()
        desc = self.descriptionEdit.text().strip()
        save_store_context(name, desc, content)



    






class MainWindow(QMainWindow):
    """运行时通过 QUiLoader 动态加载 mainwindow.ui。"""

    def __init__(self, ui_path: str | Path | None = None, parent=None):
        super().__init__(parent)
        self._load_ui(ui_path or UI_PATH)
        self._bind_widgets()
        self._init()
        self.Agent = Agent_class()
        self.stream = 0
        self.show_tools_info = 0
        self.tools_prefer = 0
        self.models = []
        # 聊天消息锚点计数：每条可见消息一个 <a name="msg-N">，N 与 message_content
        # 里第 N 个非 system 消息对应，供 listWidget 跳转（jump_to_message）用
        self._chat_anchor_count = 0
        self._init_model()
        self._connect_signals()
        self._init_menu()
        self._tool_tip()
        self._refresh_history_list()

    def _load_ui(self, ui_path: Path | str) -> None:
        ui_file = QFile(str(ui_path))
        if not ui_file.open(QIODevice.OpenModeFlag.ReadOnly):
            raise RuntimeError(f"无法打开 UI 文件: {ui_path}")

        loader = QUiLoader()
        # 不要传 parent=self：.ui 顶层也是 QMainWindow，会导致两个主窗口嵌套
        loaded = loader.load(ui_file)
        ui_file.close()

        if loaded is None:
            raise RuntimeError(f"UI 解析失败: {ui_path}")

        if isinstance(loaded, QMainWindow):
            central = loaded.takeCentralWidget() # 移除 .ui 的中央小部件，因为它可能是个嵌套窗口
            if central is not None:
                self.setCentralWidget(central) # 将 .ui 的中央小部件设置为当前窗口的中央小部件

            # 菜单栏 / 状态栏挪到当前窗口
            menubar = loaded.menuBar()
            if menubar is not None:
                self.setMenuBar(menubar)

            statusbar = loaded.statusBar()
            if statusbar is not None:
                self.setStatusBar(statusbar)

            self.setWindowTitle(loaded.windowTitle())
            self.resize(loaded.size())
            loaded.deleteLater()
        else:
            self.setCentralWidget(loaded)
    def _init(self):
        for ai in enable_ai_text:
            self.comboBoxAI.addItem(ai)
        self.comboBoxAI.setCurrentIndex(0)
        self._reload_model_combo()
        self._refresh_store_list()
    def _reload_model_combo(self):
        provider = enable_ai[self.comboBoxAI.currentIndex()]
        self.comboBoxModel.blockSignals(True) #暂时不要发送信息
        self.comboBoxModel.clear()
        for m in list_ai_models(provider):
            self.comboBoxModel.addItem(m)
        self.comboBoxModel.setCurrentIndex(0)
        self.comboBoxModel.blockSignals(False)
    
    def if_reflect(self):
        if self.checkBoxReflect.isChecked():
            if not self.Agent.enable_thinking():
                QMessageBox.information(
                    self,
                    "提示",
                    "当前平台/模型不支持深度思考（见 config.ban_thinking），已忽略该参数。",
                )
                self.checkBoxReflect.blockSignals(True)
                self.checkBoxReflect.setChecked(False)
                self.checkBoxReflect.blockSignals(False)
                self.Agent.disable_thinking()
        else:
            self.Agent.disable_thinking()

    def if_connect_web(self):
        if self.checkBoxConnectWeb.isChecked():
            if not self.Agent.enable_website():
                QMessageBox.information(
                    self,
                    "提示",
                    "当前平台/模型不支持联网（见 config.ban_web），已忽略联网参数。",
                )
                self.checkBoxConnectWeb.blockSignals(True)
                self.checkBoxConnectWeb.setChecked(False)
                self.checkBoxConnectWeb.blockSignals(False)
                self.Agent.disable_website()
        else:
            self.Agent.disable_website()

    def if_stream(self):
        self.stream = 1 if self.checkBoxStream.isChecked() else 0

    def if_show_tool_info(self):
        self.show_tools_info = 1 if self.checkBoxShowToolInfo.isChecked() else 0

    def if_tools_prefer(self):
        """Tools 优先：仅靠提示词引导先调工具（不改 tool_choice，兼容 thinking）。"""
        from llm_agent import set_tools_prefer
        self.tools_prefer = 1 if self.checkBoxToolsPrefer.isChecked() else 0
        set_tools_prefer(bool(self.tools_prefer))
        self.Agent.build_agent()

    def _sync_feature_checkboxes(self):
        provider = enable_ai[self.comboBoxAI.currentIndex()]
        model = self.comboBoxModel.currentText()

        web_ok = supports_web_search(provider, model)
        self.checkBoxConnectWeb.setEnabled(web_ok)
        if not web_ok and self.checkBoxConnectWeb.isChecked():
            self.checkBoxConnectWeb.blockSignals(True)
            self.checkBoxConnectWeb.setChecked(False)
            self.checkBoxConnectWeb.blockSignals(False)

        think_ok = supports_thinking(provider, model)
        self.checkBoxReflect.setEnabled(think_ok)
        if not think_ok and self.checkBoxReflect.isChecked():
            self.checkBoxReflect.blockSignals(True)
            self.checkBoxReflect.setChecked(False)
            self.checkBoxReflect.blockSignals(False)

        # 传图能力门控：不支持的模型（如 deepseek 纯文本）禁用加图/拖拽，并清掉已选图片，
        # 避免把 image_url 发过去触发 400 unknown variant image_url
        vision_ok = supports_vision(provider, model)
        self._vision_ok = vision_ok  # 供 eventFilter 的拖拽分支判断
        self.pushButtonAddImage.setEnabled(vision_ok)
        self.pushButtonAddImage.setToolTip(
            "添加图片" if vision_ok else "当前模型不支持传图（见 config.vision_models）"
        )
        # 预览列表也随之启用/禁用（禁用时无法拖入、无法双击删除，整体置灰）
        self.imagePreviewList.setEnabled(vision_ok)
        if not vision_ok and self.imagePreviewList.count() > 0:
            self.imagePreviewList.clear()  # 自动删除已放上的图片

    def _init_model(self):
        provider = enable_ai[self.comboBoxAI.currentIndex()]
        model = self.comboBoxModel.currentText()
        self.Agent.update_ai_base(provider, model)
        self._sync_feature_checkboxes()
        self.if_reflect()
        self.if_connect_web()
        self.if_stream()
        self.if_show_tool_info()
        self.if_tools_prefer()
    
    def _connect_signals(self):
        self.comboBoxAI.currentIndexChanged.connect(self._on_ai_changed)
        self.comboBoxModel.currentIndexChanged.connect(self._init_model)
        self.checkBoxReflect.stateChanged.connect(self.if_reflect)
        self.checkBoxConnectWeb.stateChanged.connect(self.if_connect_web)
        self.checkBoxStream.stateChanged.connect(self.if_stream)
        self.checkBoxShowToolInfo.stateChanged.connect(self.if_show_tool_info)
        self.checkBoxToolsPrefer.stateChanged.connect(self.if_tools_prefer)
        self.sendButton.clicked.connect(self.send_message_to_model)
        #self.inputEdit.returnPressed.connect(self.send_message_to_model)
        self.pushButtonRecordContext.clicked.connect(self.record_context)
        self.storeList.itemDoubleClicked.connect(self._load_save_context)
        self.pushButtonRefreshContext.clicked.connect(self._refresh_store_list)
        self.pushButtonDeleteContext.clicked.connect(self._delete_save_context)
        self.pushButtonRenameContext.clicked.connect(self._edit_save_context)
        self.pushButtonCreateChat.clicked.connect(self._create_chat)
        self.pushButtonRefreshHistory.clicked.connect(self._refresh_history_list)
        self.pushButtonRenameHistory.clicked.connect(self._rename_history)
        self.pushButtonDeleteHistory.clicked.connect(self._delete_history)
        self.historyList.itemDoubleClicked.connect(self._load_history)
        self.pushButtonRetreateChat.clicked.connect(self._retreate_chat)
        self.pushButtonAddImage.clicked.connect(self._add_image)
        self.imagePreviewList.itemDoubleClicked.connect(self._remove_image_item)
        self.pushButtonReloadTools.clicked.connect(self._reload_tools)
        self.listWidgetTpToChat.itemClicked.connect(self._on_jump_item)
        self.inputEdit.installEventFilter(self)
        self.imagePreviewList.setAcceptDrops(True)
        self.imagePreviewList.installEventFilter(self)
    
    def _tool_tip(self):
        self.comboBoxAI.setToolTip("选择AI模型")
        self.comboBoxModel.setToolTip("选择模型")
        self.checkBoxReflect.setToolTip("是否启用深度思考")
        self.checkBoxConnectWeb.setToolTip("是否启用联网")
        self.checkBoxStream.setToolTip("是否启用流式输出")
        self.checkBoxShowToolInfo.setToolTip("是否启用工具信息展示")
        self.checkBoxToolsPrefer.setToolTip(
            "Tools 优先：每轮用户消息先强制调用工具，再根据结果回答（纯闲聊也可能被要求调工具）"
        )
        self.sendButton.setToolTip("发送消息")
        self.pushButtonRecordContext.setToolTip("记录上下文")
        self.pushButtonRefreshContext.setToolTip("刷新上下文列表")
        self.pushButtonDeleteContext.setToolTip("删除上下文")
        self.pushButtonRenameContext.setToolTip("重命名上下文")
        self.pushButtonCreateChat.setToolTip("创建新对话")
        self.pushButtonRefreshHistory.setToolTip("刷新历史记录列表")
        self.pushButtonRenameHistory.setToolTip("重命名历史记录（仅改显示名，底层仍为 uuid）")
        self.pushButtonDeleteHistory.setToolTip("删除历史记录")
        self.historyList.setToolTip("历史对话列表（双击加载）")
        self.pushButtonRetreateChat.setToolTip("撤回消息")
        self.pushButtonAddImage.setToolTip("添加图片")
        self.inputEdit.setToolTip("输入消息")
        self.chatView.setToolTip("聊天记录")
        self.imagePreviewList.setToolTip("图片预览")
        self.storeList.setToolTip("存档列表")
        self.pushButtonReloadTools.setToolTip("重新加载工具")

    def _reload_tools(self):
        self.Agent.reload_tools()
        QMessageBox.information(self, "提示", "工具已重新加载")
 

    def _add_image(self):
        paths, _ = QFileDialog.getOpenFileNames(
        self, #parent父窗口
        "选择图片", #对话框标题
        "",                                   # 起始目录，空=上次/默认
        "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp)", #文件过滤器
        )
        if not paths:
            return
        for path in paths:
            self._append_image_item(path)
    
    def _append_image_item(self, source):
        pix = QPixmap() #Qt 的图像对象
        if isinstance(source, (tuple, list)):     # 字节
            pix.loadFromData(source[0]) #加载图像数据
        else:
            pix.load(source)   
        item = QListWidgetItem()
        if not pix.isNull():
            item.setIcon(QIcon(pix))
        else:
            item.setText("load fail")
        item.setData(Qt.ItemDataRole.UserRole, source) 
        item.setToolTip(str(source) if isinstance(source, str) else "") #鼠标悬停提示
        self.imagePreviewList.addItem(item)

    def _collect_images(self):
        images = []
        for i in range(self.imagePreviewList.count()):
            item = self.imagePreviewList.item(i)
            images.append(item.data(Qt.ItemDataRole.UserRole))
        return images
    
    def _remove_image_item(self, item):
        row = self.imagePreviewList.row(item)   # 先由 item 反查它的行号
        self.imagePreviewList.takeItem(row)      # takeItem 把该行移除（并返回它）


    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        if obj is self.imagePreviewList:
            # 当前模型不支持传图时，直接拒绝拖拽（拖过去显示禁止图标，无法放下）
            vision_ok = getattr(self, "_vision_ok", True)
            if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):  #检测是否为拖拽行为(鼠标拖着东西刚进入某个控件的边界那一刻触发,只发一次/鼠标拖着东西在控件内部移动的过程中持续触发，会发很多次)
                if vision_ok and event.mimeData().hasUrls():#被拖动数据的载体 mimeData() 通用数据容器 
                    event.acceptProposedAction()      # 必须 accept，否则不触发 Drop
                    return True
                event.ignore()  # 不支持传图 → 忽略，拖拽被拒绝
                return True
            elif event.type() == QEvent.Type.Drop: #如果放下了鼠标
                if not vision_ok:  # 不支持传图 → 不接收任何放下的文件
                    event.ignore()
                    return True
                for url in event.mimeData().urls(): #获取被拖动数据的url QUrl 统一资源定位符 （路径+协议头）
                    path = url.toLocalFile() #将url转换为本地文件路径
                    if path.lower().endswith(
                        (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
                    ):
                        self._append_image_item(path)
                event.acceptProposedAction() #接受拖拽行为
                return True
        if obj is self.inputEdit and event.type() == QEvent.Type.KeyPress: #检测event是否为键盘press
            key = event.key() #event.key() 返回按下的键的键码
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter): #检测大小enter
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier: #event.modifiers() 返回同时按住的修饰键的组合,用&判断是否按住了shift
                    return False           # Shift+Enter → 正常换行
                self.send_message_to_model() #执行发送消息的函数
                return True                # Enter → 发送并吞掉，不插入换行
        return super().eventFilter(obj, event) #如果event不是键盘press，则继续传递给父类处理

    def _retreate_chat(self):
        msgs = self.Agent.message_content
        last_human = -1
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].type == "human":
                last_human = i
                break
        if last_human == -1:
            QMessageBox.warning(self, "警告", "没有可撤回的用户消息")
            return
        # 把用户消息拆回「文本 + 图片」，分别还原到输入框和图片预览列表
        text, images = self._split_message_content(msgs[last_human].content)
        self.inputEdit.setPlainText(text)
        self.imagePreviewList.clear()
        for img in images:
            self._append_image_item(img)
        del msgs[last_human:] #删除该用户消息及其之后的所有回复（AI/工具）
        self._render_messages()
        self.inputEdit.setFocus()
        QMessageBox.information(self, "提示", "已撤回对话")

    def _split_message_content(self, content):
        """把消息 content 拆成 (纯文本, [图片源...])。

        图片源为 (bytes, mime) 元组，可直接交给 _append_image_item 预览、
        并在重新发送时被 _image_to_block 正确还原。
        """
        if isinstance(content, str):
            return content, []
        if not isinstance(content, list):
            return str(content), []
        text_parts = []
        images = []
        for block in content:
            if not isinstance(block, dict):
                text_parts.append(str(block))
                continue
            btype = block.get("type")
            if btype == "text":
                text_parts.append(str(block.get("text", "")))
            elif btype == "image_url":
                url = (block.get("image_url") or {}).get("url", "")
                src = self._data_url_to_source(url)
                if src is not None:
                    images.append(src)
        return "\n".join(p for p in text_parts if p), images

    @staticmethod
    def _data_url_to_source(url):
        """data:image/png;base64,XXXX → (bytes, mime)；非 data URL 原样返回（路径等）。"""
        if not url:
            return None
        if url.startswith("data:"):
            try:
                import base64
                header, b64 = url.split(",", 1)
                mime = header[5:].split(";")[0] or "image/png"
                return (base64.b64decode(b64), mime)
            except Exception:
                return None
        return url

    def _on_ai_changed(self):
        self._reload_model_combo()
        self._init_model()

    def send_message_to_model(self):
        raw_message = self.inputEdit.toPlainText()
        images = self._collect_images()
        if not raw_message.strip() and not images:
            QMessageBox.warning(self, "警告", "请输入消息")
            return
        
        text = raw_message.strip()
        self.inputEdit.clear()
        self.imagePreviewList.clear()
        self._append_chat("你", text + (f"  [附{len(images)}张图]" if images else ""))

        self._set_generating(True)
        self._old_show = self.Agent.show_result
        self.Agent.show_result = False

        stream_mode = self.stream == 1
        if stream_mode:
            self.chatView.append(f"<p>{self._role_label_html('AI')}</p>")
            self._prepare_ai_stream_format()
            self._scroll_chat_to_bottom()

        self._worker = AgentWorker(self.Agent, text, stream_mode, images, self)
        self._worker.token.connect(self._on_agent_token)
        self._worker.tool_status.connect(self._on_agent_tool_status)
        self._worker.result_ready.connect(self._on_agent_result)
        self._worker.failed.connect(self._on_agent_failed)
        self._worker.done.connect(self._on_agent_done)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _set_generating(self, generating: bool) -> None:
        if not hasattr(self, "_send_btn_text"):
            self._send_btn_text = self.sendButton.text()
        self.inputEdit.setEnabled(not generating)
        self.sendButton.setEnabled(not generating)
        self.sendButton.setText("生成中…" if generating else self._send_btn_text)
        # 生成期间禁用会读写 Agent 的控件，避免与后台线程并发冲突
        for w in (
            self.comboBoxAI,
            self.comboBoxModel,
            self.checkBoxToolsPrefer,
            self.storeList,
            self.historyList,
            self.pushButtonCreateChat,
            self.pushButtonRefreshHistory,
            self.pushButtonRenameHistory,
            self.pushButtonDeleteHistory,
            self.pushButtonRecordContext,
            self.pushButtonDeleteContext,
            self.pushButtonRenameContext,
            self.pushButtonRetreateChat,
        ):
            w.setEnabled(not generating)

    def _ai_stream_char_format(self):
        """流式 AI 正文的字符格式（绿色，与角色标签一致）。"""
        from PySide6.QtGui import QTextCharFormat, QColor
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#2e7d32"))
        return fmt

    def _prepare_ai_stream_format(self) -> None:
        """把光标移到末尾并设为 AI 流式格式，避免被工具 HTML 污染成默认色。"""
        from PySide6.QtGui import QTextCursor
        cursor = self.chatView.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.setCharFormat(self._ai_stream_char_format())
        self.chatView.setTextCursor(cursor)

    def _on_agent_token(self, tok: str) -> None:
        from PySide6.QtGui import QTextCursor
        cursor = self.chatView.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.setCharFormat(self._ai_stream_char_format())
        cursor.insertText(tok)
        self.chatView.setTextCursor(cursor)
        self._scroll_chat_to_bottom()

    def _on_agent_tool_status(self, status: str) -> None:
        """展示真实工具调用/返回；由「显示工具信息」勾选控制。"""
        if not self.show_tools_info:
            return
        self.chatView.append(
            f"<p>{self._role_label_html('系统')}<br>{self._escape_chat(status)}</p>"
        )
        # append HTML 后当前格式可能变成默认色，恢复 AI 流式绿色再继续收 token
        self._prepare_ai_stream_format()
        self._scroll_chat_to_bottom()

    def _on_agent_result(self, reply: str) -> None:
        self._append_chat("AI", reply)

    def _on_agent_failed(self, msg: str) -> None:
        self._append_chat("系统", f"请求失败: {msg}")

    def _on_agent_done(self) -> None:
        self.Agent.show_result = getattr(self, "_old_show", True)
        self._set_generating(False)
        self._refresh_jump_list()
        self._refresh_history_list()
        self._scroll_chat_to_bottom()
        self.inputEdit.setFocus()

    def _escape_chat(self, text: str) -> str:
        from html import escape
        return escape(text).replace("\n", "<br>")

    def _role_label_html(self, role: str) -> str:
        colors = {"你": "#1565c0", "AI": "#2e7d32", "系统": "#c62828"}
        color = colors.get(role, "#424242")
        return f'<span style="color:{color};font-weight:600">{role}</span>'

    def _anchor_tag(self) -> str:
        """产出下一条「用户消息」的命名锚点（并自增计数）。scrollToAnchor("msg-N") 可跳到它。"""
        tag = f'<a name="msg-{self._chat_anchor_count}"></a>'
        self._chat_anchor_count += 1
        return tag

    def jump_to_message(self, index: int) -> None:
        """跳转到第 index 条用户消息（对应 message_content 里第 index 个 human 消息）。"""
        self.chatView.scrollToAnchor(f"msg-{index}")

    def _refresh_jump_list(self) -> None:
        """用当前对话里的用户消息重建跳转列表，item 存第几条用户消息的序号。"""
        self.listWidgetTpToChat.clear()
        j = 0
        for msg in self.Agent.message_content:
            if msg.type != "human":
                continue
            summary = _content_to_text(msg.content).replace("\n", " ").strip()
            if not summary:  # 纯图片消息没有文本
                summary = "[图片]"
            item = QListWidgetItem(f"{j + 1}. {summary[:30]}")
            item.setData(Qt.ItemDataRole.UserRole, j)
            item.setToolTip(summary[:200])
            self.listWidgetTpToChat.addItem(item)
            j += 1

    def _on_jump_item(self, item) -> None:
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is not None:
            self.jump_to_message(index)

    def _append_chat(self, role: str, content: str) -> None:
        # 只给用户消息("你")加锚点，供 listWidget 定位跳转；AI/系统消息不占号
        anchor = self._anchor_tag() if role == "你" else ""
        self.chatView.append(
            f"<p>{anchor}{self._role_label_html(role)}<br>{self._escape_chat(content)}</p>"
        )
        self._scroll_chat_to_bottom()

    def _scroll_chat_to_bottom(self) -> None:
        bar = self.chatView.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _bind_widgets(self) -> None:
        """按 objectName 绑定控件，便于业务代码访问。"""
        bindings = {
            "historyList": QListWidget,
            "storeList": QListWidget,
            "listWidgetTpToChat": QListWidget,
            "chatView": QTextEdit,
            "inputEdit": QPlainTextEdit,
            "sendButton": QPushButton,
            "comboBoxAI": QComboBox,
            "comboBoxModel": QComboBox,
            "checkBoxConnectWeb": QCheckBox,
            "checkBoxReflect": QCheckBox,
            "checkBoxShowToolInfo": QCheckBox,
            "checkBoxToolsPrefer": QCheckBox,
            "checkBoxStream": QCheckBox,
            "pushButtonRefreshHistory": QPushButton,
            "pushButtonRetreateChat": QPushButton,
            "pushButtonRenameHistory": QPushButton,
            "pushButtonDeleteHistory": QPushButton,
            "pushButtonRefreshContext": QPushButton,
            "pushButtonRecordContext": QPushButton,
            "pushButtonDeleteContext": QPushButton,
            "pushButtonRenameContext": QPushButton,
            "pushButtonCreateChat": QPushButton,
            "imagePreviewList": QListWidget,
            "pushButtonAddImage": QPushButton,
            "pushButtonReloadTools": QPushButton
        }

        for name, widget_type in bindings.items():
            widget = self.findChild(widget_type, name)
            if widget is None:
                raise RuntimeError(f"UI 中未找到控件: {name}")
            setattr(self, name, widget)

    def _init_menu(self):
        """在「开始」菜单里挂一个「一键清空所有历史」动作。"""
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QMenu

        menu = self.menuBar().findChild(QMenu, "menuagent")
        if menu is None:  # 兜底：菜单没加载到就直接建一个
            menu = self.menuBar().addMenu("开始")
        action = QAction("清空历史记录", self)
        action.setToolTip("清空当前对话与临时历史记录，保留已保存的存档")
        action.triggered.connect(self._clear_all_history)
        menu.addAction(action)

    def _clear_all_history(self):
        """只清空历史记录（当前对话 + 临时上下文），保留手动存档 store_contexts。"""
        confirm = QMessageBox.question(
            self,
            "确认清空",
            "将清空当前对话与临时历史记录（不影响已保存的存档）。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            clear_temp_contexts()
        except Exception as e:
            QMessageBox.warning(self, "警告", f"清空历史记录失败: {type(e).__name__}: {e}")
            return
        self._start_new_history_session(persist_empty=True)
        QMessageBox.information(self, "提示", "已清空历史记录（存档已保留）")

    def _default_history_title(self) -> str:
        from datetime import datetime

        return datetime.now().strftime("%Y-%m-%d %H:%M")

    def _persist_current_history(self) -> None:
        """把当前对话写回 temp_contexts（有非 system 消息才写）。"""
        msgs = getattr(self.Agent, "message_content", None) or []
        if not any(getattr(m, "type", None) != "system" for m in msgs):
            return
        cid = getattr(self.Agent, "rand_id", None)
        if not cid:
            return
        try:
            self.Agent.save_context(cid)
        except Exception:
            pass

    def _start_new_history_session(
        self,
        *,
        messages=None,
        title: str | None = None,
        persist_empty: bool = False,
    ) -> str:
        """新建一条历史：底层 uuid，展示名默认当前日期；可选带入已有消息。"""
        import uuid

        new_id = uuid.uuid4().hex
        use_title = (title or "").strip() or self._default_history_title()
        if messages is None:
            self.Agent.message_content = [self.Agent.ai_role]
        else:
            self.Agent.message_content = list(messages)
            if not self.Agent.message_content or getattr(
                self.Agent.message_content[0], "type", None
            ) != "system":
                self.Agent.message_content = [
                    self.Agent.ai_role,
                    *self.Agent.message_content,
                ]
        self.Agent.rand_id = new_id
        set_active_context_id(new_id)
        has_user = any(
            getattr(m, "type", None) != "system" for m in self.Agent.message_content
        )
        if has_user or persist_empty:
            save_temp_context(
                new_id,
                dumps(self.Agent.message_content),
                title=use_title,
            )
        self.chatView.clear()
        self._chat_anchor_count = 0
        if has_user:
            self._render_messages()
        else:
            self._refresh_jump_list()
        self._refresh_history_list()
        self._select_history_item(new_id)
        return new_id

    def _create_chat(self):
        self._persist_current_history()
        self._start_new_history_session(persist_empty=True)

    def _refresh_history_list(self):
        current_id = getattr(getattr(self, "Agent", None), "rand_id", None)
        self.historyList.blockSignals(True)
        self.historyList.clear()
        for context_id, title in list_temp_contexts():
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, context_id)
            item.setToolTip(f"{title} \n id: {context_id}")
            self.historyList.addItem(item)
        self.historyList.blockSignals(False)
        if current_id:
            self._select_history_item(current_id)

    def _select_history_item(self, context_id: str) -> None:
        for i in range(self.historyList.count()):
            item = self.historyList.item(i)
            if item and item.data(Qt.ItemDataRole.UserRole) == context_id:
                self.historyList.setCurrentItem(item)
                return

    def _load_history(self, item=None):
        now_item = item or self.historyList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择历史记录")
            return
        context_id = now_item.data(Qt.ItemDataRole.UserRole)
        if not context_id:
            return
        if context_id == getattr(self.Agent, "rand_id", None):
            return
        self._persist_current_history()
        history = Agent_class.load_context(context_id)
        if not history:
            QMessageBox.warning(self, "警告", "历史记录为空或不存在")
            return
        self.Agent.rand_id = context_id
        self.Agent.message_content = convert_to_messages(history)
        set_active_context_id(context_id)
        self._render_messages()
        self._select_history_item(context_id)

    def _rename_history(self):
        now_item = self.historyList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择历史记录")
            return
        context_id = now_item.data(Qt.ItemDataRole.UserRole)
        old_name = now_item.text()
        new_name, ok = QInputDialog.getText(
            self, "重命名历史记录", "新名称：", text=old_name
        )
        if not ok:
            return
        new_name = new_name.strip()
        if not new_name:
            QMessageBox.warning(self, "警告", "名称不能为空")
            return
        if new_name == old_name:
            return
        if not rename_temp_context(context_id, new_name):
            QMessageBox.warning(self, "警告", "重命名失败")
            return
        self._refresh_history_list()

    def _delete_history(self):
        now_item = self.historyList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择历史记录")
            return
        context_id = now_item.data(Qt.ItemDataRole.UserRole)
        title = now_item.text()
        confirm = QMessageBox.question(
            self,
            "确认删除",
            f"删除历史记录「{title}」？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        delete_temp_context(context_id)
        if context_id == getattr(self.Agent, "rand_id", None):
            self._start_new_history_session(persist_empty=True)
        else:
            self._refresh_history_list()
        QMessageBox.information(self, "提示", "已删除历史记录")

    def record_context(self):
        now_message = self.Agent.message_content
        if not now_message or len([m for m in now_message if m.type != "system"]) == 0:
            QMessageBox.warning(self, "警告", "当前没有可存档的对话")
            return
        current = self.storeList.currentItem()
        default_name = current.text() if current is not None else ""
        try:
            dlg = SaveStoreDialog(now_message, self, default_name=default_name)
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.warning(self, "警告", f"打开存档窗口失败: {type(e).__name__}: {e}")
            return
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._refresh_store_list()
        QMessageBox.information(self, "提示", "已保存存档")

    def _refresh_store_list(self):
        self.storeList.clear()
        for store_id, name in list_store_contexts():
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, store_id)
            self.storeList.addItem(item)
    
    def _load_save_context(self, item=None):
        now_item = item or self.storeList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择存档")
            return
        store_id = now_item.data(Qt.ItemDataRole.UserRole)
        row = load_store_context_by_id(store_id)
        if row is None:
            QMessageBox.warning(self, "警告", "存档不存在或已被删除")
            return
        store_name, description, content = row
        try:
            raw = loads(content, allowed_objects="messages")
            messages = convert_to_messages(raw)
        except Exception as e:
            QMessageBox.warning(self, "警告", f"存档解析失败: {e}")
            return
        # 从存档继续聊：写入历史记录（新 uuid + 日期名），后续对话会追加到该历史
        self._persist_current_history()
        title = f"{self._default_history_title()} · {store_name}"
        self._start_new_history_session(messages=messages, title=title, persist_empty=True)

    def _render_messages(self) -> None:
        role_map = {"human": "你", "ai": "AI", "系统": "系统", "system": "系统"}
        self._chat_anchor_count = 0  # 整体重建：锚点计数从头开始，与用户消息序号对齐
        parts = []
        for msg in self.Agent.message_content:
            if msg.type == "system":
                continue
            role = role_map.get(msg.type, msg.type)
            # 只给用户消息(human)加锚点，序号 = 第几条用户消息
            anchor = self._anchor_tag() if msg.type == "human" else ""
            parts.append(
                f"<p>{anchor}{self._role_label_html(role)}<br>{_content_to_html(msg.content)}</p>"
            )
        self.chatView.setHtml("".join(parts))
        self._refresh_jump_list()
        self._scroll_chat_to_bottom()
    
    def _delete_save_context(self):
        now_item = self.storeList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择存档")
            return
        store_id = now_item.data(Qt.ItemDataRole.UserRole)
        delete_store_context(store_id)
        self._refresh_store_list()
        self.chatView.clear()
        self._chat_anchor_count = 0
        self.Agent.message_content = [self.Agent.ai_role]
        self._refresh_jump_list()
        QMessageBox.information(self, "提示", "已删除存档")

    def _edit_save_context(self):
        """编辑已存档记录：把数据库里选中的记录载入 SaveStoreDialog（edit 模式），
        允许重新框选区间 / 改名 / 改描述后保存。与新增大部分一致，只是 table 来源是数据库记录。"""
        now_item = self.storeList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择存档")
            return
        store_id = now_item.data(Qt.ItemDataRole.UserRole)
        row = load_store_context_by_id(store_id)
        if row is None:
            QMessageBox.warning(self, "警告", "存档不存在或已被删除")
            return
        store_name, description, content = row
        try:
            raw = loads(content, allowed_objects="messages")
            messages = convert_to_messages(raw)
        except Exception as e:
            QMessageBox.warning(self, "警告", f"存档解析失败: {e}")
            return
        try:
            dlg = SaveStoreDialog(messages, self, default_name=store_name, mode="edit_mode")
            dlg.descriptionEdit.setText(description or "")
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.warning(self, "警告", f"打开编辑窗口失败: {type(e).__name__}: {e}")
            return
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        # 若改了名字：save_store_context 按名 upsert 会新建一条，需删掉旧记录避免重复
        new_name = dlg.storeNameEdit.text().strip()
        if new_name and new_name != store_name:
            delete_store_context(store_id)
        self._refresh_store_list()
        QMessageBox.information(self, "提示", "已修改存档")

    def _rename_save_context(self):
        now_item = self.storeList.currentItem()
        if now_item is None:
            QMessageBox.warning(self, "警告", "请选择存档")
            return
        store_id = now_item.data(Qt.ItemDataRole.UserRole)
        old_name = now_item.text()
        new_name, ok = QInputDialog.getText(
            self, "重命名存档", "新名称：", text=old_name
        )
        if not ok:
            return
        new_name = new_name.strip()
        if not new_name:
            QMessageBox.warning(self, "警告", "名称不能为空")
            return
        if new_name == old_name:
            return
        if not rename_store_context(store_id, new_name):
            QMessageBox.warning(self, "警告", "该名称已存在，请换一个")
            return
        self._refresh_store_list()


    #def reload_ui(self, ui_path: str | Path | None = None) -> None:
        #"""重新加载 .ui 文件（修改界面后无需重新 uic）。"""
        #self._load_ui(ui_path or UI_PATH)
        #self._bind_widgets()
