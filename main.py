import sys


def main() -> int:
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "找不到 PySide6。请用虚拟环境运行，不要用系统 python：\n"
            "  uv run python main.py\n"
            "或在 Cursor 右下角选择解释器：\n"
            "  .venv\\Scripts\\python.exe\n"
            "然后再 Debug / 运行。"
        )
        return 1

    from ui_mainwindow import MainWindow

    app = QApplication(sys.argv)
    
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
