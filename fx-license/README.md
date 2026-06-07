# fx-license

FX 离线注册码库：设备指纹、HMAC 签名注册码（含到期日）、本地激活存储。

## 开发者签发

### 图形界面（推荐）

```bash
uv run fx-license-gui
```

在「签发」页粘贴用户的设备码、选择到期日，点击「签发注册码」后复制给用户。

### 命令行

在项目根目录设置与客户端一致的密钥（生产环境请更换 `fx_license/_secret.py` 中的默认值）：

```bash
# 可选，覆盖内置密钥
set FX_LICENSE_SECRET=your-production-secret

# 查看本机设备码
uv run fx-license device

# 为用户设备码签发（到期日含当天有效）
uv run fx-license issue --device <设备码> --expires 2026-12-31
```

将输出的 `FX1-...` 注册码发给用户。

## 客户端

FX 启动时自动校验；未激活则弹出对话框展示设备码。开发调试可设置：

```bash
set FX_SKIP_LICENSE=1
```
