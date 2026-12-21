# Capcut2DaVinci

原生 macOS 应用与 Python CLI 工具，实现 **剪映（JianyingPro）/ CapCut** 与 **DaVinci Resolve / Premiere Pro / Avid Media Composer / Pro Tools** 之间的双向时间线工作流。

## 核心功能

### 1. 剪映 / CapCut → 达芬奇 / PR / MC
- **多格式时间线导出**：
  - **FCP7 XML (`xmeml v5`)**：使用 `file:///` 标准路径、真实磁盘文件名、`<masterclipid>`、起始时码（Source TC）与卷号（Reel Name），支持 NDF / Drop-Frame。
  - **AAF (`.aaf`)**：基于 `pyaaf2` 构建 `TapeMob -> SourceMob -> MasterMob -> CompositionMob` 结构，支持转场、空间变换、变速、音频增益与注释标记。
- **独立字幕导出**：支持单独导出或与时间线同时导出：
  - **SRT (`.srt`)**：UTF-8 BOM 编码，兼容达芬奇 / Premiere 原生字幕轨。
  - **Title (`.fcpxml`)**：FCPXML 1.9 `Basic Title`，保留字体、字号、颜色、描边与屏幕位置变换。
- **完整时间线还原**：微秒/纳秒时间单位自动识别、NTSC 帧率（`23.976` / `29.97` / `59.94`）、空间变换与线性关键帧、恒定变速/倒放、曲线变速标记、基础转场、多轨音频与 `<link>` 音画绑定。
- **自动路径解析与素材重链接**：自动展开剪映打包草稿的 `##_draftpath_placeholder_..._##` 相对路径与跨用户缓存路径；支持 `--relink-dir` / GUI 重链接目录（按文件名或去后缀名匹配）并重新用 `ffprobe` 探测 TC / Reel。

### 2. 达芬奇调色独立片段回批 → 剪映工程
- 以 **原剪映工程为母版克隆另存新草稿**（绝不修改原工程），完整保留原剪映中的转场、字幕、花字、特效、贴纸、变速、关键帧与在线音乐。
- **按轨道层级 + 时间线帧区间重合度 (IoU)** 匹配镜头，不依赖文件名与素材总长，原生支持 **带 0s / 1s / 2s Handle 余量的独立片段** 及长素材截取小片段的回批。
- 自动 **1 对 1 拆分同源多段剪辑的材质 ID**；支持保留/重置剪映缩放位移变换；若原视频含同期声而调色片无音轨，自动拆出同步音轨保留原片声音。
- **默认将调色片拷贝进新草稿 `Resources/local/`** 并写入相对占位符路径，他人拿到工程文件夹即可直接在线打开；同时支持取消勾选改用绝对路径直连。
- 同步写入根目录与 `Timelines/<MAIN_ID>/` 下的 `draft_info.json`、`.bak`、`template-2.tmp` 与 `draft_meta_info.json` 快照。

### 3. macOS 原生 SwiftUI 界面
- 提供 **「剪映 → 达芬奇」** 与 **「达芬奇回批 → 剪映」** 双模式切换、时间线轨道与字幕预览、镜头替换匹配对照表，以及关键字段的鼠标悬停详细说明（Tooltips）。
- 支持一键生成 `.dmg` 安装包（`gui/build_dmg.sh`）。

## 安装与使用

### 直接安装 DMG（macOS Apple Silicon）
从 [Releases](https://github.com/ZhangZiyang-DFTT/Capcut2DaVinci/releases) 下载 `Capcut2DaVinci-0.3.1.dmg`，双击后将 `Capcut2DaVinci.app` 拖入 `Applications`。首次打开若遇自签名提示，请在 **系统设置 → 隐私与安全性** 点击「仍要打开」。

### 本地依赖
- Python 3.9+（`pip3 install -e .`，包含 `pyaaf2>=1.7.0`）
- `ffmpeg` / `ffprobe`（用于精确探测源 TC、Reel、帧率及音视频流）

### CLI 示例

```bash
# 扫描本机剪映 / CapCut 草稿
PYTHONPATH=src python3 -m capcut2davinci.cli list

# 导出 FCP7 XML + AAF + SRT + Title
PYTHONPATH=src python3 -m capcut2davinci.cli convert "<草稿目录>" -f both --subtitle-format both -o output

# 仅单独导出字幕（SRT + Title）
PYTHONPATH=src python3 -m capcut2davinci.cli convert "<草稿目录>" -f none --subtitle-format both -o output

# 预览达芬奇调色回批匹配结果
PYTHONPATH=src python3 -m capcut2davinci.cli preview-relink "<原剪映草稿>" --xml "<回批.xml>"

# 执行调色回批另存（默认拷贝调色片进 Resources/local）
PYTHONPATH=src python3 -m capcut2davinci.cli relink-xml "<原剪映草稿>" --xml "<回批.xml>" -o "<输出目录>"
```

### 从源码构建 App 与 DMG

```bash
./gui/build_app.sh
./gui/build_dmg.sh
```

### 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
