"""Android APK 构建工具（tools/android_apk.py）的专用配置。

敏感路径建议写在同目录 .env（勿提交），例如：
    ANDROID_SDK_DIR=C:\\Users\\你\\AppData\\Local\\Android\\Sdk
    JAVA_HOME=C:\\Program Files\\Android\\Android Studio\\jbr

本文件只放非敏感默认值；真实路径优先读环境变量 / .env。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_DIR = Path(__file__).resolve().parent
load_dotenv(_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip().strip('"').strip("'")


# 可在本文件写死，或用环境变量 / .env 覆盖
# 例: android_sdk_dir = r"C:\Users\me\AppData\Local\Android\Sdk"
android_sdk_dir = _env("ANDROID_SDK_DIR") or _env("ANDROID_HOME") or _env("ANDROID_SDK_ROOT") or ""
java_home = _env("JAVA_HOME") or ""

# 生成工程与 APK 的默认输出根目录（相对项目根或绝对路径）
default_output_dir = _env("ANDROID_APK_OUTPUT_DIR") or "output/android_apps"

# Gradle 版本（首次构建会下载到 tools_config/android/.cache）
gradle_version = _env("ANDROID_GRADLE_VERSION") or "8.7"

# 编译 SDK / 构建工具
compile_sdk = int(_env("ANDROID_COMPILE_SDK") or "34")
min_sdk = int(_env("ANDROID_MIN_SDK") or "24")
target_sdk = int(_env("ANDROID_TARGET_SDK") or "34")

# 构建超时（秒）
build_timeout = int(_env("ANDROID_BUILD_TIMEOUT") or "900")

# 是否允许工具调用当前 AI 根据需求生成 MainActivity（需可用的 LLM）
allow_ai_codegen = (_env("ANDROID_ALLOW_AI_CODEGEN") or "1") not in ("0", "false", "False", "no")
