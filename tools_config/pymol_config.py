"""PyMOL 结构工具（tools/pymol_structure.py）的专用配置。

路径优先级（在工具内）：
1. 环境变量 PYMOL_EXE
2. 本文件的 pymol_exe
3. PATH 中的 pymol / pymol.exe / PyMOLWin.exe
4. 若干常见 Windows / conda 安装位置
"""

# 本地 PyMOL 可执行文件路径（空则自动探测；也可设环境变量 PYMOL_EXE）
# Windows 示例: r"C:\Program Files\PyMOL\PyMOLWin.exe" 或 conda 环境里的 pymol.exe
pymol_exe = ""
