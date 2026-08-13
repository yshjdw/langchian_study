"""专门制作简易 Android 应用并尝试产出 APK 的工具。

给 agent 用：
- build_android_apk：按需求生成 Android 工程，并在本机有 SDK/JDK 时执行 Gradle 打出 debug APK

依赖本机环境（不是 pip 包）：
1. JDK 17+（可用 Android Studio 自带的 jbr）
2. Android SDK（platforms;android-34 与 build-tools）
3. 首次构建会下载 Gradle 到 tools_config/android/.cache

配置见 tools_config/android/config.py 与同目录 .env。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from urllib.request import urlretrieve

from langchain_core.tools import tool

try:
    from tools_config.android import config as android_cfg
except ImportError:  # pragma: no cover
    android_cfg = None

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_CACHE_DIR = _PROJECT_ROOT / "tools_config" / "android" / ".cache"

_PKG_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\-]+")


def _cfg(name: str, default=None):
    if android_cfg is None:
        return default
    return getattr(android_cfg, name, default)


def _resolve_sdk() -> Path | None:
    raw = (_cfg("android_sdk_dir") or "").strip()
    candidates = []
    if raw:
        candidates.append(Path(os.path.expandvars(raw)).expanduser())
    for key in ("ANDROID_SDK_DIR", "ANDROID_HOME", "ANDROID_SDK_ROOT"):
        v = (os.getenv(key) or "").strip()
        if v:
            candidates.append(Path(v))
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
    if local.is_dir():
        candidates.append(local)
    home = Path.home() / "AppData" / "Local" / "Android" / "Sdk"
    if home.is_dir():
        candidates.append(home)
    for c in candidates:
        try:
            if c.is_dir():
                return c.resolve()
        except OSError:
            continue
    return None


def _resolve_java_home() -> Path | None:
    raw = (_cfg("java_home") or os.getenv("JAVA_HOME") or "").strip()
    candidates = []
    if raw:
        candidates.append(Path(os.path.expandvars(raw)).expanduser())
    # Android Studio JBR
    for p in (
        Path(r"C:\Program Files\Android\Android Studio\jbr"),
        Path(r"C:\Program Files\Android\Android Studio\jre"),
        Path.home() / "AppData" / "Local" / "Programs" / "Android" / "Android Studio" / "jbr",
    ):
        candidates.append(p)
    for c in candidates:
        java = c / "bin" / ("java.exe" if os.name == "nt" else "java")
        if java.is_file():
            return c.resolve()
    # PATH 上的 java
    which = shutil.which("java")
    if which:
        bindir = Path(which).resolve().parent
        # .../bin/java -> home
        if bindir.name.lower() == "bin":
            return bindir.parent
    return None


def _sanitize_app_name(name: str) -> str:
    name = (name or "MyApp").strip() or "MyApp"
    name = _SAFE_NAME_RE.sub("_", name)
    return name[:64]


def _sanitize_package(pkg: str) -> str:
    pkg = (pkg or "com.example.myapp").strip().lower()
    if not _PKG_RE.match(pkg):
        raise ValueError(
            f"非法 package_name: {pkg!r}。须类似 com.example.myapp（全小写，点分段）。"
        )
    return pkg


def _output_root() -> Path:
    raw = (_cfg("default_output_dir") or "output/android_apps").strip()
    p = Path(os.path.expandvars(raw)).expanduser()
    if not p.is_absolute():
        p = _PROJECT_ROOT / p
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _default_main_activity(package: str, app_label: str, screen_text: str) -> str:
    # 转义为 Java 字符串
    def jesc(s: str) -> str:
        return (
            s.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\r", "")
            .replace("\n", "\\n")
        )

    text = jesc(screen_text or f"Hello from {app_label}")
    label = jesc(app_label)
    return f"""package {package};

import android.app.Activity;
import android.os.Bundle;
import android.widget.ScrollView;
import android.widget.TextView;
import android.graphics.Color;
import android.view.Gravity;
import android.util.TypedValue;

public class MainActivity extends Activity {{
    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        ScrollView scroll = new ScrollView(this);
        TextView tv = new TextView(this);
        tv.setText("{text}");
        tv.setTextColor(Color.BLACK);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        tv.setPadding(48, 48, 48, 48);
        tv.setGravity(Gravity.START);
        tv.setContentDescription("{label}");
        scroll.addView(tv);
        setContentView(scroll);
    }}
}}
"""


def _ai_main_activity(package: str, app_label: str, requirements: str) -> str | None:
    if not _cfg("allow_ai_codegen", True):
        return None
    try:
        from llm_agent import AI_class, build_current_ai, get_active_context_id
    except Exception:  # noqa: BLE001
        return None
    try:
        context_id = get_active_context_id()
        history = AI_class.load_context(context_id) if context_id else []
        model = build_current_ai(show_result=False, thinking=False, message_content=history)
        prompt = (
            f"写一个完整的 Android Java 源文件 MainActivity.java，满足需求：{requirements}\n"
            f"要求：package 必须是 {package}；类名必须是 MainActivity；继承 Activity（不要 AppCompat）；\n"
            f"应用显示名概念：{app_label}；不要用 Kotlin；不要 markdown 代码围栏；不要解释；只输出纯 Java 代码。"
        )
        raw = model.user_chat(prompt, mode="invoke") or ""
        code = raw.strip()
        if code.startswith("```"):
            code = re.sub(r"^```(?:java)?\s*", "", code)
            code = re.sub(r"\s*```$", "", code)
        if "class MainActivity" not in code or f"package {package}" not in code:
            return None
        return code
    except Exception:  # noqa: BLE001
        return None


def _scaffold_project(
    project_dir: Path,
    *,
    app_name: str,
    package: str,
    main_java: str,
    compile_sdk: int,
    min_sdk: int,
    target_sdk: int,
    sdk_dir: Path | None,
) -> None:
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True)

    pkg_path = "/".join(package.split("."))
    app_dir = project_dir / "app"
    java_dir = app_dir / "src" / "main" / "java" / pkg_path
    res_dir = app_dir / "src" / "main" / "res"

    _write(
        project_dir / "settings.gradle",
        'rootProject.name = "GeneratedApp"\ninclude ":app"\n',
    )
    _write(
        project_dir / "build.gradle",
        """buildscript {
    repositories {
        google()
        mavenCentral()
    }
    dependencies {
        classpath "com.android.tools.build:gradle:8.2.2"
    }
}

allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

task clean(type: Delete) {
    delete rootProject.buildDir
}
""",
    )
    _write(
        project_dir / "gradle.properties",
        """org.gradle.jvmargs=-Xmx2048m -Dfile.encoding=UTF-8
android.useAndroidX=true
android.nonTransitiveRClass=true
""",
    )
    if sdk_dir is not None:
        # local.properties 需要正斜杠或转义反斜杠
        sdk_escaped = str(sdk_dir).replace("\\", "\\\\")
        _write(project_dir / "local.properties", f"sdk.dir={sdk_escaped}\n")

    _write(
        app_dir / "build.gradle",
        f"""plugins {{
    id "com.android.application"
}}

android {{
    namespace "{package}"
    compileSdk {compile_sdk}

    defaultConfig {{
        applicationId "{package}"
        minSdk {min_sdk}
        targetSdk {target_sdk}
        versionCode 1
        versionName "1.0"
    }}

    buildTypes {{
        release {{
            minifyEnabled false
        }}
        debug {{
            minifyEnabled false
        }}
    }}

    compileOptions {{
        sourceCompatibility JavaVersion.VERSION_17
        targetCompatibility JavaVersion.VERSION_17
    }}
}}
""",
    )

    _write(
        app_dir / "src" / "main" / "AndroidManifest.xml",
        f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <application
        android:allowBackup="true"
        android:label="@string/app_name"
        android:supportsRtl="true"
        android:theme="@android:style/Theme.Material.Light.NoActionBar">
        <activity
            android:name=".MainActivity"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
""",
    )
    _write(
        res_dir / "values" / "strings.xml",
        f"""<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">{app_name}</string>
</resources>
""",
    )
    _write(java_dir / "MainActivity.java", main_java)


def _ensure_gradle(version: str) -> Path:
    """返回可用的 gradle 可执行文件路径（必要时下载发行版到 cache）。"""
    which = shutil.which("gradle")
    if which:
        return Path(which)

    dist_dir = _CACHE_DIR / f"gradle-{version}"
    gradle_bin = dist_dir / "bin" / ("gradle.bat" if os.name == "nt" else "gradle")
    if gradle_bin.is_file():
        return gradle_bin

    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = _CACHE_DIR / f"gradle-{version}-bin.zip"
    url = f"https://services.gradle.org/distributions/gradle-{version}-bin.zip"
    if not zip_path.is_file():
        urlretrieve(url, zip_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(_CACHE_DIR)
    if not gradle_bin.is_file():
        raise RuntimeError(f"Gradle 解压后未找到: {gradle_bin}")
    return gradle_bin


def _run_gradle(project_dir: Path, java_home: Path, timeout: int) -> tuple[bool, str]:
    version = str(_cfg("gradle_version") or "8.7")
    try:
        gradle = _ensure_gradle(version)
    except Exception as e:  # noqa: BLE001
        return False, f"准备 Gradle 失败: {type(e).__name__}: {e}"

    env = os.environ.copy()
    env["JAVA_HOME"] = str(java_home)
    env["ANDROID_HOME"] = str(_resolve_sdk() or "")
    env["ANDROID_SDK_ROOT"] = env["ANDROID_HOME"]
    # 把 java 放 PATH 前面
    env["PATH"] = str(java_home / "bin") + os.pathsep + env.get("PATH", "")

    cmd = [str(gradle), "assembleDebug", "--no-daemon"]
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return False, f"Gradle 构建超时（>{timeout}s）"
    except Exception as e:  # noqa: BLE001
        return False, f"启动 Gradle 失败: {type(e).__name__}: {e}"

    log = (completed.stdout or "") + "\n" + (completed.stderr or "")
    if completed.returncode != 0:
        # 截断日志
        if len(log) > 6000:
            log = log[-6000:]
        return False, f"Gradle 失败 (code={completed.returncode}):\n{log}"
    return True, log[-2000:] if len(log) > 2000 else log


def _find_apk(project_dir: Path) -> Path | None:
    out = project_dir / "app" / "build" / "outputs" / "apk" / "debug"
    if not out.is_dir():
        return None
    apks = sorted(out.glob("*.apk"), key=lambda p: p.stat().st_mtime, reverse=True)
    return apks[0] if apks else None


@tool
def build_android_apk(
    requirements: str,
    app_name: str = "MyApp",
    package_name: str = "com.example.myapp",
    screen_text: str = "",
    output_dir: str = "",
    use_ai_for_ui: bool = True,
    skip_build: bool = False,
) -> str:
    """Create a simple Android app project and build a debug APK on THIS machine.

    Use this when the user wants an Android application delivered as an .apk file.
    This tool scaffolds a minimal Java Activity app, optionally asks the current AI
    to generate MainActivity from requirements, then runs Gradle assembleDebug.

    Prerequisites (configured in tools_config/android/):
    - JDK 17+ (JAVA_HOME or Android Studio jbr)
    - Android SDK with platform matching compileSdk (default 34)
    Without SDK/JDK, the project is still generated; APK build will be skipped with guidance.

    Args:
        requirements: what the app should do (used for AI UI codegen and as fallback screen text).
        app_name: display / folder name (e.g. "HelloDemo").
        package_name: Java package / applicationId, like com.example.hello.
        screen_text: optional fixed text shown if not using AI UI (or as AI fallback).
        output_dir: optional directory for the project; empty = tools_config default output root.
        use_ai_for_ui: if True, try to generate MainActivity.java via the current LLM.
        skip_build: if True, only generate sources, do not run Gradle.
    """
    try:
        app = _sanitize_app_name(app_name)
        package = _sanitize_package(package_name)
    except ValueError as e:
        return str(e)

    req = (requirements or "").strip()
    if not req and not (screen_text or "").strip():
        return "请提供 requirements 或 screen_text，说明应用要做什么 / 显示什么。"

    compile_sdk = int(_cfg("compile_sdk") or 34)
    min_sdk = int(_cfg("min_sdk") or 24)
    target_sdk = int(_cfg("target_sdk") or 34)
    timeout = int(_cfg("build_timeout") or 900)

    if output_dir.strip():
        base = Path(os.path.expandvars(output_dir.strip())).expanduser()
        if not base.is_absolute():
            base = _PROJECT_ROOT / base
        base.mkdir(parents=True, exist_ok=True)
        project_dir = (base / app).resolve()
    else:
        project_dir = _output_root() / app

    main_java = None
    ai_note = "未使用 AI 生成界面"
    if use_ai_for_ui and req:
        main_java = _ai_main_activity(package, app, req)
        if main_java:
            ai_note = "已用当前 AI 生成 MainActivity.java"
        else:
            ai_note = "AI 生成失败或未启用，已回退到简易 TextView 模板"

    if not main_java:
        body = (screen_text or "").strip() or req or f"Hello from {app}"
        main_java = _default_main_activity(package, app, body)

    sdk = _resolve_sdk()
    java_home = _resolve_java_home()
    _scaffold_project(
        project_dir,
        app_name=app,
        package=package,
        main_java=main_java,
        compile_sdk=compile_sdk,
        min_sdk=min_sdk,
        target_sdk=target_sdk,
        sdk_dir=sdk,
    )

    lines = [
        "【Android 工程已生成】",
        f"工程目录: {project_dir}",
        f"应用名: {app}",
        f"包名: {package}",
        f"compileSdk/minSdk/targetSdk: {compile_sdk}/{min_sdk}/{target_sdk}",
        f"界面代码: {ai_note}",
        f"SDK: {sdk or '未检测到（请在 tools_config/android/.env 配置 ANDROID_SDK_DIR）'}",
        f"JAVA_HOME: {java_home or '未检测到'}",
    ]

    if skip_build:
        lines.append("已按 skip_build=True 跳过编译。可在工程目录手动执行: gradle assembleDebug")
        return "\n".join(lines)

    if sdk is None or java_home is None:
        lines.append("")
        lines.append("【未产出 APK】缺少本机构建环境。请安装 Android Studio 或命令行 SDK，并配置：")
        lines.append("1) 复制 tools_config/android/.env.example 为 .env")
        lines.append("2) 填写 ANDROID_SDK_DIR 与 JAVA_HOME（可用 Android Studio 的 jbr）")
        lines.append("3) SDK Manager 安装 platforms;android-34 与对应 build-tools")
        lines.append("4) 重新调用本工具（或在工程目录自行 gradle assembleDebug）")
        lines.append("")
        lines.append("说明: 本工具打的是 debug APK，可直接安装到已开「未知来源/调试」的设备；正式上架需自行签名 release。")
        return "\n".join(lines)

    # 粗查 platform
    platform = sdk / "platforms" / f"android-{compile_sdk}"
    if not platform.is_dir():
        lines.append("")
        lines.append(
            f"警告: 未找到 {platform}。若构建失败，请用 sdkmanager 安装 platforms;android-{compile_sdk}"
        )

    lines.append("")
    lines.append("正在 Gradle assembleDebug …")
    ok, log = _run_gradle(project_dir, java_home, timeout)
    if not ok:
        lines.append("【构建失败】")
        lines.append(log)
        return "\n".join(lines)

    apk = _find_apk(project_dir)
    if apk is None:
        lines.append("Gradle 成功但未找到 APK，请检查 app/build/outputs/apk/debug/")
        lines.append(log)
        return "\n".join(lines)

    # 复制一份到工程外便于取用
    final_apk = project_dir.parent / f"{app}-debug.apk"
    try:
        shutil.copy2(apk, final_apk)
        apk_out = final_apk
    except OSError:
        apk_out = apk

    lines.append("【已真实产出 APK】")
    lines.append(f"APK: {apk_out}")
    lines.append(f"大小: {apk_out.stat().st_size} 字节")
    lines.append("类型: debug（未做正式签名）。安装: adb install -r <apk> 或传到手机安装。")
    return "\n".join(lines)


@tool
def android_build_env_info() -> str:
    """Check whether this machine can build Android APKs (SDK / JDK detection).

    Use before build_android_apk if the user asks whether Android build tools are ready,
    or after a failed APK build to diagnose missing ANDROID_SDK_DIR / JAVA_HOME.
    """
    sdk = _resolve_sdk()
    java = _resolve_java_home()
    lines = [
        f"ANDROID SDK: {sdk or '未找到'}",
        f"JAVA_HOME: {java or '未找到'}",
        f"配置目录: {_PROJECT_ROOT / 'tools_config' / 'android'}",
        f"默认输出: {_output_root()}",
        f"Gradle 版本(配置): {_cfg('gradle_version') or '8.7'}",
        f"compileSdk: {_cfg('compile_sdk') or 34}",
    ]
    if sdk:
        plat = sdk / "platforms"
        if plat.is_dir():
            plats = sorted(p.name for p in plat.iterdir() if p.is_dir())
            lines.append(f"已装 platforms: {', '.join(plats) or '(无)'}")
        bt = sdk / "build-tools"
        if bt.is_dir():
            tools = sorted(p.name for p in bt.iterdir() if p.is_dir())
            lines.append(f"已装 build-tools: {', '.join(tools) or '(无)'}")
    if sdk and java:
        lines.append("结论: 环境看起来可尝试 build_android_apk。")
    else:
        lines.append("结论: 尚不能本地出包，请按 tools_config/android/.env.example 配置后再试。")
    return "\n".join(lines)


TOOLS = [build_android_apk, android_build_env_info]

# 无额外 pip 依赖；构建依赖本机 JDK + Android SDK（见 tools_config/android/）
TOOL_DEPS = []
