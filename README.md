# 拂尘 Fuvo

绿色的 Windows 系统清理与修复工具。单个 exe，免安装，不开机自启，不常驻后台，没有广告，不联网上传任何数据。所有改动都先备份，随时可以还原。

> 绿色承诺：删掉 exe 和旁边的 `拂尘数据` 文件夹就等于彻底卸载。

## 公开构建（Build in Public）

拂尘是一个 build in public 项目：开发进度、功能取舍、真机踩坑和清理前后对比，都在 X 上公开记录 —— [@gong_jianx54415](https://x.com/gong_jianx54415)。功能建议和反馈也欢迎直接在 X 上说，开发者本人（杀毒软件出身）会看每一条。

Built in public — follow the journey, get release notes and before/after demos on X: [@gong_jianx54415](https://x.com/gong_jianx54415).

## 下载

到 [Releases](https://github.com/jimmygong863/fuchen/releases/latest) 下载 `Fuvo.exe`（拂尘），双击即可运行，无需安装。

v0.7.0 的 `Fuvo.exe` SHA256：

```
ebae2ca8e3fc618d10e375b19381f9c64e5bba5eb816a0f477d64b084f688ffb
```

可在 PowerShell 中用 `Get-FileHash Fuvo.exe -Algorithm SHA256` 核对。

## 功能

- **电脑体检**：汇总各项检查，打 0～100 分；只检查不改动，点“一键修复”才修。
- **断网急救**：清除失效代理、被篡改的 hosts 和 DNS、WinHTTP 代理；启用被禁用的网卡、恢复网络服务；重置 Winsock 和 TCP/IP。
- **垃圾清理**：临时文件、更新缓存、缩略图、错误报告、浏览器缓存、回收站等。
- **系统修复 / 常见问题**：恢复被禁用的任务管理器、注册表编辑器等；修复文件关联；重建图标缓存；重置 Windows 更新。
- **浏览器防篡改 / 右键菜单 / 注册表清理**：清理前自动备份（注册表导出 .reg）。
- **启动管理 / 开机速度 / 服务优化**：列出开机启动项、计划任务、服务，可开关，可恢复。
- **C 盘瘦身 / 磁盘分析 / 卸载残留 / 去广告 / 隐私清理**。
- **文件工具**：重复文件（CRC32 + 逐字节核对）、相似图片（按画面内容）、文件粉碎、误删恢复、C 盘搬家、按文件名和内容找文件。
- **软件卸载 / 备份还原**。
- **实用工具**：WiFi 密码与热点、屏幕与电源、声音、摄像头、打印机、显示与投屏。

## 技术架构

- Python 编写。界面用 pywebview + 系统自带 WebView2 加载本地网页（`winclean/gui/web/`），用 PyInstaller 打成单个 exe。
- `winclean/backend/`：平台抽象层。`windows.py` 等是真机后端（winreg / ctypes / netsh）；`sim*.py` 是模拟 Windows，用于在 Linux 上开发和测试。
- `winclean/modules/`：各功能模块，只依赖后端接口，不直接碰系统。
- `winclean/cli.py`：命令行入口；`tests/test_all.py`：自动测试。
- 支持中文和英文界面（`winclean/i18n/`）。

## 运行（开发）

需要 Python 3.10+。

```bash
pip install -r requirements.txt
python launcher.py          # 打开图形界面
python -m winclean scan --json
```

命令行用法见 `winclean/cli.py` 顶部说明，完整说明见 [使用说明.md](使用说明.md)，设计见 [设计说明.md](设计说明.md)。

## 打包 exe（Windows）

需要 Python 3.12。双击 `build.bat`，或手动执行：

```bash
pip install -r requirements-dev.txt
python packaging/make_icon.py packaging/icon.ico
pyinstaller packaging/fuchen.spec --noconfirm --clean
```

输出为 `dist/拂尘.exe`。也可以在 GitHub Actions 里手动运行工作流下载打包产物。

## 测试

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
```

## 许可

[MIT](LICENSE)
