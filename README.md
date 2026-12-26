# FX

面向工程资料整理的 Windows 桌面工作台。在虚拟目录树里管理文件，并在同一窗口完成预览、外部编辑回写、表格批量生成、证件检查、CAD 与地图等操作。

主要运行平台是 **Windows x64**。`cadcore`、`fx-word-diff` 只提供 Windows wheel；`pywin32` 也只在 Windows 上安装。Python 版本固定为 **3.13**（见 `.python-version` 与 `requires-python`）。

## 安装

先安装 [uv](https://docs.astral.sh/uv/)，再在仓库根目录执行：

```powershell
uv sync
```

`uv sync` 会按 `uv.lock` 安装运行依赖和开发依赖（含 pytest）。`cadcore`、`cad-editor`、`fx-word-diff`、`pyovobj` 从 `thirdparty/` 的 wheel 安装，不走 PyPI。

如需跳过开发依赖，只装运行环境：

```powershell
uv sync --no-dev
```

开发时可复制示例配置（不要把本地配置提交进仓库）：

```powershell
copy config.toml.example config.toml
copy .env.example .env
```

`.env` 里可设置 `FX_SKIP_LICENSE=1`，启动时跳过注册码校验。

## 运行

在仓库根目录启动图形界面：

```powershell
uv run fx
```

也可以：

```powershell
uv run python -m fx
uv run python main.py
```

应用数据写在**启动时的当前工作目录**下的 `.fx/`，不是用户主目录，也不是安装目录。请在打算存放工作区数据的目录里启动。

## 测试

安装开发依赖后，在仓库根目录执行：

```powershell
uv run pytest
```

pytest 默认收集 `tests/`，配置见 `pyproject.toml` 的 `[tool.pytest.ini_options]`。缺少本机样例、Office 或可选扩展时，对应测试会跳过。

推送到 GitHub 或打开 Pull Request 时，`.github/workflows/tests.yml` 会在 `windows-latest`、Python 3.13 上执行 `uv sync --frozen` 和 `uv run pytest`。
