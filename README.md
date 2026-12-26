# FX

FX 是面向工程资料整理的本地工作台：在虚拟目录树里管理文件，并完成预览、外部编辑回写、表格批量生成、CAD 与地图等操作。

## 安装

需要 Python 3.13 与 [uv](https://docs.astral.sh/uv/)。在仓库根目录执行：

```bash
uv sync --group dev
```

Windows 开发机请使用仓库 `thirdparty/` 中的预编译 wheel。CAD 相关扩展目前只提供 Windows 包。

## 运行

```bash
uv run fx
```

也可以：

```bash
uv run python main.py
```

## 测试

```bash
uv run pytest
```

提交与 Pull Request 会在 Windows + Python 3.13 上跑同一套测试。
