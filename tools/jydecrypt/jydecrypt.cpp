// jydecrypt — 剪映 / CapCut macOS 草稿解密工具
//
// 原理：调用本机剪映（VideoFusion-macOS / JianyingPro / CapCut）
// 自带的 libvideoeditor.dylib 中的 lvve::EncryptUtils，因此算法和
// 版本支持跟随已安装的剪映。
//
// v12.0.0 的 libvideoeditor 会检查调用方签名，未签名程序会被
// “process_signature_not_official” 拒绝。第一次解密失败后，本工具
// 在库的可写数据段内定位授权状态结构，把其中的 “已检查” 字节清 0，
// 该结构被重新读取时就会跳过授权检查（不修改磁盘上的库）。
//
// 编译：见同目录 build.sh

#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace fs = std::filesystem;

namespace {

// ---------------------------------------------------------------------------
// 基础文件工具
// ---------------------------------------------------------------------------

bool readFile(const fs::path& p, std::string& out) {
  std::ifstream f(p, std::ios::binary);
  if (!f) return false;
  std::ostringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

bool writeFile(const fs::path& p, const std::string& data) {
  std::error_code ec;
  if (p.has_parent_path()) fs::create_directories(p.parent_path(), ec);
  std::ofstream f(p, std::ios::binary);
  if (!f) return false;
  f.write(data.data(), static_cast<std::streamsize>(data.size()));
  return f.good();
}

bool isDirectory(const fs::path& p) {
  std::error_code ec;
  return fs::is_directory(p, ec);
}

std::string jsonEscape(const std::string& s) {
  std::string out;
  out.reserve(s.size() + 8);
  for (unsigned char c : s) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if (c < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof(buf), "\\u%04x", c);
          out += buf;
        } else {
          out += static_cast<char>(c);
        }
    }
  }
  return out;
}

bool looksLikeJson(const std::string& s) {
  size_t i = 0;
  while (i < s.size() && (s[i] == ' ' || s[i] == '\n' || s[i] == '\r' || s[i] == '\t')) ++i;
  return i < s.size() && (s[i] == '{' || s[i] == '[');
}

// 与 libvideoeditor 中的 maybeEncrypted 一致：首字符为 0-9/A-K/a-k。
bool maybeEncrypted(const std::string& s) {
  if (s.empty()) return false;
  const unsigned char c = static_cast<unsigned char>(s[0]);
  return (c >= '0' && c <= '9') || (c >= 'A' && c <= 'K') || (c >= 'a' && c <= 'k');
}

bool isSubPath(const fs::path& child, const fs::path& parent) {
  auto ci = child.begin();
  auto pi = parent.begin();
  for (; pi != parent.end(); ++pi, ++ci) {
    if (ci == child.end() || *ci != *pi) return false;
  }
  return true;
}

// ---------------------------------------------------------------------------
// 查找 libvideoeditor.dylib
// ---------------------------------------------------------------------------

std::string appToLib(const fs::path& app) {
  if (app.extension() == ".dylib") return app.string();
  return (app / "Contents" / "Frameworks" / "libvideoeditor.dylib").string();
}

std::string findLibrary(const std::string& appOpt, const std::string& libOpt) {
  if (!libOpt.empty()) return fs::absolute(libOpt).string();

  if (!appOpt.empty()) {
    const std::string p = appToLib(appOpt);
    if (fs::exists(p)) return fs::absolute(p).string();
  }

  if (const char* env = std::getenv("JYDECRYPT_LIB")) {
    if (*env && fs::exists(env)) return fs::absolute(env).string();
  }
  if (const char* env = std::getenv("JYDECRYPT_APP")) {
    const std::string p = appToLib(env);
    if (*env && fs::exists(p)) return fs::absolute(p).string();
  }

  // 已知名称优先（当前机器是 VideoFusion-macOS.app）。
  const std::vector<std::string> preferred = {
      "/Applications/VideoFusion-macOS.app",
      "/Applications/JianyingPro.app",
      "/Applications/CapCut.app",
      "/Applications/CapCut-Pro.app",
  };
  for (const auto& app : preferred) {
    const std::string p = appToLib(app);
    if (fs::exists(p)) return p;
  }

  // 兜底：扫描 /Applications 和 ~/Applications 下的 *.app。
  std::vector<fs::path> roots{"/Applications"};
  if (const char* home = std::getenv("HOME")) {
    roots.push_back(fs::path(home) / "Applications");
  }
  std::error_code ec;
  for (const auto& root : roots) {
    if (!fs::exists(root, ec)) continue;
    for (const auto& entry : fs::directory_iterator(root, ec)) {
      if (ec) break;
      if (!entry.is_directory(ec)) continue;
      if (entry.path().extension() != ".app") continue;
      const std::string p = appToLib(entry.path());
      if (fs::exists(p, ec)) return p;
    }
  }
  return {};
}

// ---------------------------------------------------------------------------
// 库的静态初始化会向 stdout 打印 "bytenn"/"mobilecv2" 信息。
// --stdout 模式下需要把这些信息改道到 stderr。
// ---------------------------------------------------------------------------
struct ScopedStdoutToStderr {
  int saved = -1;
  ScopedStdoutToStderr() {
    std::fflush(stdout);
    saved = dup(STDOUT_FILENO);
    if (saved >= 0) dup2(STDERR_FILENO, STDOUT_FILENO);
  }
  ~ScopedStdoutToStderr() {
    std::fflush(stdout);
    if (saved >= 0) {
      dup2(saved, STDOUT_FILENO);
      close(saved);
    }
  }
};

// ---------------------------------------------------------------------------
// EncryptUtils 调用与授权绕过
// ---------------------------------------------------------------------------

using EnableFn = void (*)(void*, bool);
using DecryptFn = std::string (*)(void*, const std::string&, const std::string&, bool&);
using EncryptFn = std::string (*)(void*, const std::string&);

struct LoggerFns {
  void* (*getLogger)() = nullptr;
  void (*setLogLevel)(void*, const std::string&) = nullptr;
  void (*setAlogFunction)(
      void*,
      void (*)(const char*, const char*, int, const char*, int, const char*, ...),
      void (*)(char, char)) = nullptr;
};

void libAlog(const char* file, const char* func, int line, const char* tag, int level,
             const char* msg, ...) {
  (void)tag;
  std::fprintf(stderr, "[lib:%d] %s:%d %s\n", level, file ? file : "?", line,
               msg ? msg : "");
}

void libAlog2(char, char) {}

bool isKnownReason(const std::string& s) {
  static const char* kReasons[] = {
      "trusted_host_process_not_found",
      "trusted_host_process",
      "host_process_unavailable",
      "process_name_not_allowed",
      "process_path_not_allowed",
      "process_signature_not_official",
      "process_path_unavailable",
  };
  for (const char* r : kReasons) {
    if (s == r) return true;
  }
  return false;
}

struct Engine {
  void* handle = nullptr;
  void* libBase = nullptr;
  void* dummy = nullptr;
  EnableFn enable = nullptr;
  DecryptFn decrypt = nullptr;
  EncryptFn encrypt = nullptr;
  bool authPatched = false;
  bool verbose = false;
  std::vector<void*> authCandidates;

  ~Engine() {
    delete[] static_cast<char*>(dummy);
    if (handle) dlclose(handle);
  }

  bool open(const std::string& libPath, std::string& err) {
    ScopedStdoutToStderr guard;
    handle = dlopen(libPath.c_str(), RTLD_NOW | RTLD_GLOBAL);
    if (!handle) {
      const char* e = dlerror();
      err = std::string("dlopen 失败: ") + (e ? e : "unknown");
      return false;
    }
    enable = reinterpret_cast<EnableFn>(
        dlsym(handle, "_ZN4lvve12EncryptUtils6enableEb"));
    decrypt = reinterpret_cast<DecryptFn>(
        dlsym(handle,
              "_ZN4lvve12EncryptUtils7decryptERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEES9_Rb"));
    encrypt = reinterpret_cast<EncryptFn>(
        dlsym(handle,
              "_ZN4lvve12EncryptUtils7encryptERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE"));
    if (!enable || !decrypt || !encrypt) {
      err = "libvideoeditor 中未找到 EncryptUtils::enable/decrypt/encrypt 符号";
      return false;
    }

    dummy = new char[64]();
    enable(dummy, true);

    Dl_info dli;
    if (dladdr(reinterpret_cast<void*>(decrypt), &dli) && dli.dli_fbase) {
      libBase = dli.dli_fbase;
    }
    return true;
  }

  void setVerbose(bool v) {
    verbose = v;
    if (!v) return;
    LoggerFns fns;
    fns.getLogger =
        reinterpret_cast<void* (*)()>(dlsym(handle, "_ZN4lvve6Logger9getLoggerEv"));
    fns.setLogLevel = reinterpret_cast<void (*)(void*, const std::string&)>(
        dlsym(handle,
              "_ZN4lvve6Logger11setLogLevelERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE"));
    fns.setAlogFunction = reinterpret_cast<void (*)(
        void*, void (*)(const char*, const char*, int, const char*, int, const char*, ...),
        void (*)(char, char))>(
        dlsym(handle,
              "_ZN4lvve6Logger15setAlogFunctionEPFvPKcS2_iS2_iS2_zEPFvccE"));
    if (fns.getLogger && fns.setLogLevel && fns.setAlogFunction) {
      void* logger = fns.getLogger();
      if (logger) {
        fns.setLogLevel(logger, "DEBUG");
        fns.setAlogFunction(logger, libAlog, libAlog2);
      }
    }
  }

  bool readCString(const void* ptr, std::string& out, size_t maxLen = 96) {
    if (!ptr) return false;
    char buf[128];
    std::memset(buf, 0, sizeof(buf));
    const size_t n = std::min(maxLen, sizeof(buf) - 1);
    vm_size_t sz = 0;
    if (vm_read_overwrite(mach_task_self(), reinterpret_cast<vm_address_t>(ptr), n,
                          reinterpret_cast<vm_address_t>(buf), &sz) != KERN_SUCCESS) {
      return false;
    }
    buf[sizeof(buf) - 1] = 0;
    out.assign(buf);
    return !out.empty();
  }

  // 扫描 libvideoeditor 的可写数据段，寻找授权状态结构。
  //
  // 授权失败后结构头部为 { checked=1, authorized=0 }，偏移 +8 处是一个
  // libc++ std::string（长字符串）或短字符串，内容为拒绝原因，例如
  // "trusted_host_process_not_found"。把 checked 字节清 0 后，后续
  // decrypt 会跳过签名检查。
  void collectAuthCandidates() {
    authCandidates.clear();
    if (!libBase) return;
    const auto* header = reinterpret_cast<const mach_header_64*>(libBase);
    if (header->magic != MH_MAGIC_64) return;

    const uint8_t* cmdPtr = reinterpret_cast<const uint8_t*>(header + 1);
    for (uint32_t i = 0; i < header->ncmds; ++i) {
      const auto* lc = reinterpret_cast<const load_command*>(cmdPtr);
      if (lc->cmd == LC_SEGMENT_64) {
        const auto* seg = reinterpret_cast<const segment_command_64*>(lc);
        const bool writable = (seg->initprot & 0x2) != 0;
        if (writable && seg->vmsize >= 0x20) {
          uint8_t* start =
              static_cast<uint8_t*>(libBase) + static_cast<uint64_t>(seg->vmaddr);
          const uint64_t end = seg->vmsize;
          for (uint64_t off = 0; off + 0x20 <= end; off += 8) {
            uint8_t* p = start + off;
            if (p[0] != 1 || p[1] != 0) continue;
            bool zeroPadding = true;
            for (int k = 2; k < 8; ++k) {
              if (p[k] != 0) {
                zeroPadding = false;
                break;
              }
            }
            if (!zeroPadding) continue;
            uint64_t ptr = 0;
            std::memcpy(&ptr, p + 8, sizeof(ptr));
            std::string reason;
            if (readCString(reinterpret_cast<void*>(ptr), reason) &&
                isKnownReason(reason)) {
              if (verbose) {
                std::fprintf(stderr, "[auth] candidate %p reason=%s\n", (void*)p,
                             reason.c_str());
              }
              authCandidates.push_back(p);
            }
          }
        }
      }
      cmdPtr += lc->cmdsize;
    }
  }

  std::string callDecrypt(const std::string& input, bool& flag) {
    ScopedStdoutToStderr guard;
    return decrypt(dummy, input, "decrypt", flag);
  }

  std::string callEncrypt(const std::string& input) {
    ScopedStdoutToStderr guard;
    return encrypt(dummy, input);
  }

  bool tryPatchAndDecrypt(const std::string& input, std::string& out) {
    if (authPatched) return false;
    collectAuthCandidates();
    for (void* vp : authCandidates) {
      uint8_t* p = static_cast<uint8_t*>(vp);
      const uint8_t saved = p[0];
      p[0] = 0;
      bool flag = false;
      out = callDecrypt(input, flag);
      if (!out.empty()) {
        authPatched = true;
        if (verbose) std::fprintf(stderr, "[auth] patched %p\n", vp);
        return true;
      }
      p[0] = saved;
    }
    return false;
  }

  // 返回 true 表示解密成功（空输入也视为成功）。wasEncrypted 由库给出。
  bool decryptString(const std::string& input, std::string& out, bool& wasEncrypted,
                     std::string& err) {
    bool flag = false;
    out = callDecrypt(input, flag);
    wasEncrypted = flag;
    if (!out.empty() || input.empty()) return true;

    std::string retry;
    if (tryPatchAndDecrypt(input, retry)) {
      out = std::move(retry);
      return true;
    }
    err = "libvideoeditor 解密失败（授权被拒或输入不是密文）";
    return false;
  }

  bool encryptString(const std::string& input, std::string& out, std::string& err) {
    out = callEncrypt(input);
    if (out.empty() && !input.empty()) {
      err = "libvideoeditor 加密失败";
      return false;
    }
    return true;
  }
};

// ---------------------------------------------------------------------------
// 草稿目录处理
// ---------------------------------------------------------------------------

bool isDraftCandidate(const fs::path& rel) {
  const std::string name = rel.filename().string();
  if (name == ".DS_Store") return false;
  const std::string ext = rel.extension().string();
  if (ext == ".json" || ext == ".bak" || ext == ".tmp" || ext == ".save") return true;
  if (name == "draft_settings" || name == "project.json") return true;
  return false;
}

struct Record {
  std::string path;
  std::string action;
  size_t inputSize = 0;
  size_t outputSize = 0;
  bool looksEncrypted = false;
  bool jsonLike = false;
  std::string error;
};

void writeManifest(const fs::path& outDir, const std::string& libPath,
                   const fs::path& input, const std::vector<Record>& records) {
  std::ofstream f(outDir / "jydecrypt_manifest.json", std::ios::binary);
  if (!f) return;
  f << "{\n";
  f << "  \"tool\": \"jydecrypt\",\n";
  f << "  \"mode\": \"draft\",\n";
  f << "  \"input\": \"" << jsonEscape(input.string()) << "\",\n";
  f << "  \"output\": \"" << jsonEscape(outDir.string()) << "\",\n";
  f << "  \"library\": \"" << jsonEscape(libPath) << "\",\n";
  f << "  \"files\": [\n";
  for (size_t i = 0; i < records.size(); ++i) {
    const Record& r = records[i];
    f << "    {";
    f << "\"path\": \"" << jsonEscape(r.path) << "\", ";
    f << "\"action\": \"" << jsonEscape(r.action) << "\", ";
    f << "\"input_size\": " << r.inputSize << ", ";
    f << "\"output_size\": " << r.outputSize << ", ";
    f << "\"looks_encrypted\": " << (r.looksEncrypted ? "true" : "false") << ", ";
    f << "\"json_like\": " << (r.jsonLike ? "true" : "false");
    if (!r.error.empty()) f << ", \"error\": \"" << jsonEscape(r.error) << "\"";
    f << "}" << (i + 1 == records.size() ? "" : ",") << "\n";
  }
  f << "  ]\n";
  f << "}\n";
}

int runDraft(Engine& engine, const fs::path& input, const fs::path& outDir,
             const std::string& libPath, bool verbose) {
  std::error_code ec;
  const fs::path inputAbs = fs::absolute(input, ec);
  const fs::path outAbs = fs::absolute(outDir, ec);
  if (!fs::exists(inputAbs, ec) || !isDirectory(inputAbs)) {
    std::fprintf(stderr, "错误: 草稿目录不存在: %s\n", inputAbs.c_str());
    return 1;
  }

  // 先收集，再写入，允许 outDir 在 input 内部。
  std::vector<fs::path> rels;
  for (const auto& entry :
       fs::recursive_directory_iterator(inputAbs, fs::directory_options::skip_permission_denied, ec)) {
    if (ec) break;
    if (!entry.is_regular_file(ec)) continue;
    const fs::path p = entry.path();
    if (isSubPath(fs::weakly_canonical(p, ec), fs::weakly_canonical(outAbs, ec))) continue;
    const fs::path rel = fs::relative(p, inputAbs, ec);
    if (isDraftCandidate(rel)) rels.push_back(rel);
  }
  std::sort(rels.begin(), rels.end());
  fs::create_directories(outAbs, ec);

  std::vector<Record> records;
  int failed = 0;
  for (const auto& rel : rels) {
    const fs::path src = inputAbs / rel;
    const fs::path dst = outAbs / rel;
    std::string data;
    Record r;
    r.path = rel.generic_string();
    if (!readFile(src, data)) {
      r.action = "failed";
      r.error = "读取失败";
      ++failed;
      records.push_back(r);
      std::fprintf(stderr, "[FAIL] %s: 读取失败\n", r.path.c_str());
      continue;
    }
    r.inputSize = data.size();
    r.looksEncrypted = maybeEncrypted(data);

    std::string out = data;
    if (!data.empty() && r.looksEncrypted) {
      bool wasEncrypted = false;
      std::string err;
      if (engine.decryptString(data, out, wasEncrypted, err)) {
        r.action = "decrypted";
      } else {
        // 某些 .bak 可能不是 EncryptUtils 格式；保留原件继续处理其他文件。
        r.action = "copied";
        r.error = err;
        out = data;
        if (verbose) std::fprintf(stderr, "[WARN] %s: %s，已按原样复制\n",
                                  r.path.c_str(), err.c_str());
      }
    } else {
      r.action = "copied";
    }
    if (!writeFile(dst, out)) {
      r.action = "failed";
      r.error = "写入失败";
      ++failed;
      records.push_back(r);
      std::fprintf(stderr, "[FAIL] %s: 写入失败\n", r.path.c_str());
      continue;
    }
    r.outputSize = out.size();
    r.jsonLike = looksLikeJson(out);
    records.push_back(r);
    std::printf("[%s] %s -> %s (%zu -> %zu bytes)\n", r.action.c_str(),
                r.path.c_str(), dst.c_str(), r.inputSize, r.outputSize);
  }

  writeManifest(outAbs, libPath, inputAbs, records);
  std::printf("完成: %zu 个文件, 失败 %d, 输出目录 %s\n", records.size(), failed,
              outAbs.c_str());
  return failed == 0 ? 0 : 1;
}

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------

void usage(const char* argv0) {
  std::printf(
      "jydecrypt — 剪映 / CapCut macOS 草稿解密\n"
      "\n"
      "用法:\n"
      "  %s [选项] <文件>\n"
      "  %s [选项] <草稿目录>\n"
      "\n"
      "选项:\n"
      "  -o, --out <路径>     输出文件（单文件）或输出目录（草稿目录）\n"
      "      --stdout         单文件解密结果写到 stdout\n"
      "  -e, --encrypt        加密明文文件（仅单文件）\n"
      "      --app <路径>     剪映/CapCut .app 路径（默认自动查找）\n"
      "      --lib <路径>     直接指定 libvideoeditor.dylib\n"
      "  -v, --verbose        输出库的安全检查日志\n"
      "  -h, --help           显示本帮助\n"
      "\n"
      "说明:\n"
      "  * 目录模式会递归处理 .json/.bak/.tmp/.save 等文件，保持相对路径，\n"
      "    原草稿不会被修改；输出目录内会生成 jydecrypt_manifest.json。\n"
      "  * 单文件模式默认输出到 <文件>.dec；已解密的明文会原样输出。\n"
      "  * --lib 也可通过环境变量 JYDECRYPT_LIB 指定。\n"
      "\n"
      "示例:\n"
      "  %s --out ./samples/12月17日 \\\n"
      "    \"$HOME/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/12月17日\"\n"
      "  %s --out ./draft_info.json --stdout ./draft_info.json\n",
      argv0, argv0, argv0, argv0);
}

struct Options {
  std::string input;
  std::string out;
  std::string app;
  std::string lib;
  bool encrypt = false;
  bool toStdout = false;
  bool verbose = false;
  bool help = false;
};

bool parseArgs(int argc, char** argv, Options& o) {
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    auto need = [&](const char* name) -> const char* {
      if (i + 1 >= argc) {
        std::fprintf(stderr, "错误: %s 需要一个参数\n", name);
        return nullptr;
      }
      return argv[++i];
    };
    if (a == "-h" || a == "--help") {
      o.help = true;
    } else if (a == "-e" || a == "--encrypt") {
      o.encrypt = true;
    } else if (a == "--stdout") {
      o.toStdout = true;
    } else if (a == "-v" || a == "--verbose") {
      o.verbose = true;
    } else if (a == "-o" || a == "--out") {
      const char* v = need("--out");
      if (!v) return false;
      o.out = v;
    } else if (a == "--app") {
      const char* v = need("--app");
      if (!v) return false;
      o.app = v;
    } else if (a == "--lib") {
      const char* v = need("--lib");
      if (!v) return false;
      o.lib = v;
    } else if (!a.empty() && a[0] == '-') {
      std::fprintf(stderr, "错误: 未知选项 %s\n", a.c_str());
      return false;
    } else if (o.input.empty()) {
      o.input = a;
    } else {
      std::fprintf(stderr, "错误: 多余参数 %s\n", a.c_str());
      return false;
    }
  }
  return true;
}

}  // namespace

bool reexecWithLibraryPath(const std::string& libPath, char** argv) {
  if (std::getenv("JYDECRYPT_REEXECED")) return false;
  const fs::path dir = fs::path(libPath).parent_path();
  std::string dyld = dir.string();
  if (const char* old = std::getenv("DYLD_LIBRARY_PATH")) {
    if (*old) dyld += std::string(":") + old;
  }
  setenv("DYLD_LIBRARY_PATH", dyld.c_str(), 1);
  setenv("JYDECRYPT_REEXECED", "1", 1);

  char exe[PATH_MAX];
  uint32_t size = sizeof(exe);
  if (_NSGetExecutablePath(exe, &size) != 0) return false;
  execv(exe, argv);
  return false;
}

int main(int argc, char** argv) {
  Options opt;
  if (!parseArgs(argc, argv, opt)) return 2;
  if (opt.help) {
    usage(argv[0]);
    return 0;
  }
  if (opt.input.empty()) {
    usage(argv[0]);
    return 2;
  }

  const std::string libPath = findLibrary(opt.app, opt.lib);
  if (libPath.empty()) {
    std::fprintf(stderr,
                 "错误: 未找到 libvideoeditor.dylib。请用 --app 或 --lib 指定剪映/CapCut。\n");
    return 1;
  }
  if (opt.verbose) std::fprintf(stderr, "[lib] %s\n", libPath.c_str());

  Engine engine;
  std::string err;
  if (!engine.open(libPath, err)) {
    // 依赖库可能通过 @rpath 引用同目录的其它 dylib。若首次加载失败，
    // 带上 DYLD_LIBRARY_PATH 重新执行一次自身。
    reexecWithLibraryPath(libPath, argv);  // 成功时不会返回
    std::fprintf(stderr, "错误: %s\n", err.c_str());
    return 1;
  }
  engine.setVerbose(opt.verbose);

  const fs::path inputPath = fs::absolute(opt.input);
  if (isDirectory(inputPath)) {
    if (opt.encrypt) {
      std::fprintf(stderr, "错误: 目录模式不支持 --encrypt\n");
      return 2;
    }
    fs::path outDir;
    if (!opt.out.empty()) {
      outDir = opt.out;
    } else {
      outDir = inputPath;
      outDir += "_plain";
    }
    return runDraft(engine, inputPath, outDir, libPath, opt.verbose);
  }

  std::string data;
  if (!readFile(inputPath, data)) {
    std::fprintf(stderr, "错误: 无法读取 %s\n", inputPath.c_str());
    return 1;
  }

  std::string out;
  if (opt.encrypt) {
    if (!engine.encryptString(data, out, err)) {
      std::fprintf(stderr, "错误: %s\n", err.c_str());
      return 1;
    }
  } else {
    bool wasEncrypted = false;
    if (!engine.decryptString(data, out, wasEncrypted, err)) {
      if (!maybeEncrypted(data)) {
        // 已经是明文：解密接口在某些版本会返回空，此时直接原样输出。
        out = data;
      } else {
        std::fprintf(stderr, "错误: %s\n", err.c_str());
        return 1;
      }
    }
  }

  if (opt.toStdout) {
    std::fwrite(out.data(), 1, out.size(), stdout);
    return 0;
  }

  fs::path outPath;
  if (!opt.out.empty()) {
    outPath = opt.out;
  } else {
    outPath = inputPath;
    outPath += ".dec";
  }
  if (!writeFile(outPath, out)) {
    std::fprintf(stderr, "错误: 无法写入 %s\n", outPath.c_str());
    return 1;
  }
  if (opt.verbose) {
    std::fprintf(stderr, "[ok] %s (%zu bytes)\n", outPath.c_str(), out.size());
  }
  return 0;
}
