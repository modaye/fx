# docxtpl（FX fork）

基于 [python-docx-template](https://github.com/elapouya/python-docx-template) **0.20.2** 的本地 fork。

上游子文档（`Subdoc`）合并时沿用主模板同名样式，子文档里 `Heading 4` 等内置样式的加粗会被冲掉。
本 fork 在 `docxcompose>=2.2.0` 上默认开启 `preserve_styles`：冲突样式复制改名后挂回段落，不把格式写死进 run。

## 相对上游的改动

- `SubdocComposer` / `Subdoc` 支持 `preserve_styles`（默认 `True`）
- `attach_parts` 每次重置 `_current_preserved_styles`，避免多次嵌入串状态
- 复制样式后重写 `basedOn` / `next` / `link`，避免子文档 `styleId=a`（Normal）撞上主模板同 id 的其它样式（如「正文图标题」居中）
- 依赖 `docxcompose>=2.2.0`（上游把 subdoc 做成 optional extra，本包始终需要）

## 使用

仍 `import docxtpl`；由 workspace 源替换 PyPI 包：

```toml
[tool.uv.sources]
docxtpl = { workspace = true }
```

版本号：`0.20.2+fx.2`（本地版本后缀，便于辨认）。

## 与 docxtplrs（Rust）的对照

`scripts/compare_docxtplrs_subdoc.py` 用同一套 styleId 撞车夹具对比本 fork 与
[docxtplrs](https://github.com/yiyinzhang/docxtplrs)：

| | 加粗 | 不继承「正文图标题」居中 | basedOn 策略 |
|--|--|--|--|
| fx-docxtpl | 保留 | 是 | 映射到主模板同名 Normal |
| docxtplrs `new_subdoc` | 保留 | 是 | 冲突 id 改名并**复制**子文档 Normal（如 `a_1`） |

Rust 侧样式图更完整；FX 生产路径仍默认本 fork，整栈切换需另接 postprocess / 编号修补等。
