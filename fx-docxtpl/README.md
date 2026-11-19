# docxtpl（FX fork）

基于 [python-docx-template](https://github.com/elapouya/python-docx-template) **0.20.2** 的本地 fork。

上游子文档（`Subdoc`）合并时沿用主模板同名样式，子文档里 `Heading 4` 等内置样式的加粗会被冲掉。
本 fork 在 `docxcompose>=2.2.0` 上默认开启 `preserve_styles`：冲突样式复制改名后挂回段落，不把格式写死进 run。

## 相对上游的改动

- `SubdocComposer` / `Subdoc` 支持 `preserve_styles`（默认 `True`）
- `attach_parts` 每次重置 `_current_preserved_styles`，避免多次嵌入串状态
- 依赖 `docxcompose>=2.2.0`（上游把 subdoc 做成 optional extra，本包始终需要）

## 使用

仍 `import docxtpl`；由 workspace 源替换 PyPI 包：

```toml
[tool.uv.sources]
docxtpl = { workspace = true }
```

版本号：`0.20.2+fx.1`（本地版本后缀，便于辨认）。
