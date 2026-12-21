# jydecrypt

剪映（VideoFusion-macOS）/ CapCut macOS 草稿解密工具。调用本机已安装剪映自带的
`libvideoeditor.dylib`，因此加密算法和版本支持随已安装的剪映走，不依赖逆向出的固定密钥。

## 已验证环境

- macOS 26.7.3，Apple Silicon（工具本身是 arm64 + x86_64 universal 二进制）
- 剪映 `12.0.0`，`/Applications/VideoFusion-macOS.app`
- 测试草稿：`draft_info.json`、`draft_meta_info.json`、`template-2.tmp`、`.backup/*.bak`
  均可解密为合法 JSON
- 另外用上游样例密文做了加解密往返测试

## 使用

工具位于 `tools/jydecrypt/bin/jydecrypt`，需要本机已安装剪映或 CapCut。

```sh
cd /Users/rainbow/Documents/Develop/Capcut2DaVinci

# 解密单个文件（默认输出到 <文件>.dec）
./tools/jydecrypt/bin/jydecrypt "原草稿/draft_info.json"

# 解密单个文件并指定输出
./tools/jydecrypt/bin/jydecrypt --out ./draft_info.plain.json "原草稿/draft_info.json"

# 直接写到 stdout
./tools/jydecrypt/bin/jydecrypt --stdout "原草稿/draft_info.json"

# 解密整个草稿目录，保持相对路径，原目录不变
./tools/jydecrypt/bin/jydecrypt --out ./samples/12月17日 \
  "$HOME/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/12月17日"
```

目录模式会递归处理 `.json`、`.bak`、`.tmp`、`.save` 以及 `draft_settings`，自动判断
文件原本是明文还是密文：

- 密文：调用 `libvideoeditor` 解密；
- 明文：原样复制；
- 原样复制的 `.bak` 如果不是 `EncryptUtils` 格式，会保留原件继续处理其它文件。

输出目录内会生成 `jydecrypt_manifest.json`，记录每个文件的动作、原始大小、解出大小、
是否为 JSON 以及库路径，便于后续转换器核对。

### 其它选项

```sh
# 手动指定 app 或 dylib
./bin/jydecrypt --app /Applications/VideoFusion-macOS.app --stdout draft_info.json
./bin/jydecrypt --lib /path/to/libvideoeditor.dylib --stdout draft_info.json

# 查看库内部的授权检查日志
./bin/jydecrypt --verbose --stdout draft_info.json

# 加密（往返测试/工具链验证）
./bin/jydecrypt --encrypt --out draft_info.json.enc plain.json
```

也可以不传 `--app`，工具会自动在以下位置查找：

- `$JYDECRYPT_LIB` / `$JYDECRYPT_APP`
- `/Applications/VideoFusion-macOS.app`
- `/Applications/JianyingPro.app`
- `/Applications/CapCut.app`
- `/Applications`、`~/Applications` 下任何包含 `Contents/Frameworks/libvideoeditor.dylib` 的 `.app`

## 为什么直接调用会失败

在剪映 `12.0.0` 中，`lvve::EncryptUtils::decrypt` 会先做宿主进程授权检查。未签名
程序第一次调用时会得到：

```text
[SECURITY] reject decrypt from unauthorized host, operation=decrypt_v1,
reason=trusted_host_process_not_found, detail=process_signature_not_official
```

允许的进程名和 Team ID 写在库中（`JianyingPro,CapCut,VideoFusion-macOS,
bun-packaged-server,videoeditor-service-bun,lyra-cli,bun` 以及
`X2JNK7LY8J,22MMUN2RN5`），但用命令行直接启动的未签名程序不满足官方签名条件。

本工具的处理方式（只在进程内存里，不改磁盘文件）：

1. 第一次 `decrypt` 失败后，库已经把授权状态结构初始化到自己的可写数据段；
2. 该结构头两个字节是 `checked=1, authorized=0`，偏移 `+8` 处是拒绝原因字符串；
3. 工具在 `libvideoeditor.dylib` 的可写段中扫描这个结构；
4. 把 `checked` 字节清零后重试一次 `decrypt`。库再次读取该结构时认为“尚未检查”，
   直接进入解密逻辑。

扫描按结构特征而不是固定偏移定位，因此小版本升级通常仍可用；大版本若改动了
`EncryptUtils` 的授权结构，才需要更新工具。`--verbose` 可以看到 `[auth] candidate`
和 `[auth] patched` 日志。

## 依赖库与输出

`libvideoeditor.dylib` 依赖同目录下的 `@rpath` 动态库（例如 `libAGFX.dylib`）。
工具首次用 `dlopen` 加载失败时，会自动带上
`DYLD_LIBRARY_PATH=<app>/Contents/Frameworks` 重新执行自身一次；也可以手动设置：

```sh
DYLD_LIBRARY_PATH=/Applications/VideoFusion-macOS.app/Contents/Frameworks \
  ./bin/jydecrypt ...
```

库静态初始化会往 stdout 写 `V bytenn espresso version`、`mobilecv2` 等字样，
所以工具在库调用期间把 stdout 临时改道到 stderr；`--stdout` 的输出是干净的。

首次加载时偶尔会看到一条 Swift 符号重复的 `objc[...]` 提示，属于剪映自带库的
已知噪声，不影响解密。

## 构建与自检

```sh
cd tools/jydecrypt
./build.sh
./tests/smoke.sh
```

`build.sh` 会优先构建 arm64 + x86_64 universal 二进制；工具不链接
`libvideoeditor.dylib`，只在运行时通过 `dlopen` 按需加载，所以编译不依赖剪映。

## 限制与注意

- 只能在安装了剪映/CapCut 的 macOS 上使用（依赖其自带 dylib）。
- 目录模式默认输出到 `<输入目录>_plain`，指定 `--out` 时按指定位置输出。
- 只写输出目录，不修改原草稿，也不修改 `/Applications` 下的 app。
- 加密后的密文是 Base64 文本；解密入口接收的是文件原始字节，**不要先做 Base64 解码**。
- 不同的剪映版本可能改变授权检查内部结构。当前实现已验证 `12.0.0`；如遇新版失败，
  先在 `--verbose` 下确认第一条 `[SECURITY]` 日志，再更新 `jydecrypt.cpp`。
