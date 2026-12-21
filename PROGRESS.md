# Capcut2DaVinci 工作进度与交接说明

> 更新时间：2026-12-18

> **状态更新（2026-12-18）**：此前唯一的阻塞项——剪映 v12.0.0 草稿解密——已解决。
> 通用解密器为 `tools/jydecrypt/bin/jydecrypt`，本次草稿已解密到 `samples/12月17日/`。
> 完整交接内容、实际 schema 与后续步骤见 [HANDOFF.md](HANDOFF.md)。

## 一、 当前工作进度

1. **已完成**：
   - 本地剪映工程定位与目录结构探查：
     - 草稿路径：[12月17日](file:///Users/rainbow/Movies/JianyingPro/User%20Data/Projects/com.lveditor.draft/12%E6%9C%8817%E6%97%A5)
     - 剪映版本：`12.0.0`（`/Applications/VideoFusion-macOS.app`）
     - 多时间线结构识别：工程内包含明文索引 [Timelines/project.json](file:///Users/rainbow/Movies/JianyingPro/User%20Data/Projects/com.lveditor.draft/12%E6%9C%8817%E6%97%A5/Timelines/project.json)，主时间线 ID 为 `FF162853-C075-46CB-B226-94A7283A8D50`（名称：`时间线01`）。
   - GitHub 参考方案调研与整体架构设计（详见规划文档 [implementation_plan.md](file:///Users/rainbow/.gemini/antigravity/brain/554e68d6-c7af-461a-8cee-df65a14a1afa/implementation_plan.md)）：
     - 确定目标输出格式为达芬奇 `FCP7 XML (xmeml v5, .xml)` + 可读结构摘要 `*_timeline.json`。
     - 完成出入点/变速、缩放/位移/旋转/透明度、基础转场与余量保护、音视频 `<link>` 同步的转换方案设计。
   - 测试环境工具确认：本机已具备 `python3`（`3.9.6`）、`clang++`、`ffprobe`（`/opt/homebrew/bin/ffprobe`）。

2. **尚未创建业务代码**：
   - 工作区 [Capcut2DaVinci](file:///Users/rainbow/Documents/Develop/Capcut2DaVinci) 当前仅包含本说明文件（此前测试解密桥接的临时目录 `native/` 已清理）。

---

## 二、 无法由我完成的部分（阻塞点）

### 1. 剪映 `v12.0.0` 草稿文件解密
以下核心工程文件在本地均以密文形式存储（非纯文本 JSON），且目录中不存在包含实际时间线内容的明文备份（`template.tmp` 仅为空模板，`"duration":0`）：
- [draft_info.json](file:///Users/rainbow/Movies/JianyingPro/User%20Data/Projects/com.lveditor.draft/12%E6%9C%8817%E6%97%A5/draft_info.json)
- [Timelines/FF162853-C075-46CB-B226-94A7283A8D50/draft_info.json](file:///Users/rainbow/Movies/JianyingPro/User%20Data/Projects/com.lveditor.draft/12%E6%9C%8817%E6%97%A5/Timelines/FF162853-C075-46CB-B226-94A7283A8D50/draft_info.json)
- [draft_meta_info.json](file:///Users/rainbow/Movies/JianyingPro/User%20Data/Projects/com.lveditor.draft/12%E6%9C%8817%E6%97%A5/draft_meta_info.json)
- `template-2.tmp` 及 `.backup/*.bak`

### 2. 无法通过外部程序调用 `libvideoeditor.dylib` 完成解密
实测通过外部 C++ 程序调用本机剪映动态库 `/Applications/VideoFusion-macOS.app/Contents/Frameworks/libvideoeditor.dylib` 的公开接口（`DraftIO::createIO` / `lvve::EncryptUtils::decrypt`）时，动态库触发宿主进程授权校验并拒绝解密：
```text
[DEBUG][encrypt_utils_impl.cpp:isDecryptAuthorized:79][LYRA] [SECURITY] reject decrypt from unauthorized host, operation=decrypt_v1, reason=trusted_host_process_not_found, detail=process_name_not_allowed
```
受安全与合规规范限制，我无法绕过、伪造进程身份、拦截校验或逆向提取密钥/算法来破解加密草稿。

---

## 三、 需要你配合完成的内容

请你自行完成草稿解密，并建议按以下任一方式提供明文 JSON 给我继续后续开发（**注意保留原始草稿备份，不要破坏原工程**）：

1. **方式 A（推荐，直接放到工作区副本目录）**：
   在工作区内新建目录，例如 `samples/12月17日/`，将解密后的明文 JSON 放入其中：
   - 必需：主时间线 `draft_info.json`（对应原工程中的 `Timelines/FF162853-C075-46CB-B226-94A7283A8D50/draft_info.json` 或根目录 `draft_info.json`；若两者都解密了可以都保留）。
   - 可选但建议：解密后的 `draft_meta_info.json`（用于校验工程名与素材元信息）。
2. **方式 B（若你直接将原工程原地解密或放在其他目录）**：
   解密后告知我对应的明文 JSON 路径即可。

---

## 四、 你完成解密后我将继续实施的内容

拿到明文草稿 JSON 后，我会按以下顺序继续推进并交付可用工具：

1. **核查剪映 `v12.0.0` 实际 JSON Schema**：
   - 确认样本中 `tracks`、`segments`、`materials`、`canvas_config`、`transitions`、`speeds` 及变换参数（`clip.scale`、`clip.transform`、`clip.rotation`、`clip.alpha`）的真实字段格式与时间单位（微秒/纳秒）。
2. **实现核心解析与中间模型（`Timeline IR`）**：
   - 实现 `loader.py`（支持明文 JSON 与 `Timelines/project.json` 多时间线结构，支持 `--all-timelines`）。
   - 实现 `media_probe.py`（通过 `ffprobe` 探测源素材真实分辨率、帧率及内嵌音频流通道）。
   - 实现 `parser.py` 与 `transform.py`（处理出入点、恒定变速/倒放、空间变换坐标换算、转场重叠与手柄余量检查、音视频轨道分离与同步）。
3. **实现达芬奇 `FCP7 XML (xmeml v5)` 导出器与 CLI**：
   - 输出标准 `.xml`（兼容 DaVinci Resolve 导入）及核对用的 `*_timeline.json`。
   - 对无法原生一一对应的剪映特效转场，按约定降级为同帧长 `Cross Dissolve` 并在切点生成带原转场名称的 `<marker>`。
   - 补齐 `audio` 同步逻辑：包含视频内嵌音轨（`<link>` 绑定）与独立音频轨（音量与淡入淡出关键帧），并在无音频工程下输出合法的空轨占位。
4. **测试与实测验证**：
   - 编写自动化单元测试（覆盖多轨视频、含音频/无音频、缩放位移、多种转场与边缘余量保护）。
   - 将你的 `12月17日` 样本实际转换为 `.xml`，供你在 DaVinci Resolve 中导入验收并微调参数。
