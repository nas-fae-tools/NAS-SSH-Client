# 绿联 NAS SSH 客户端 · 完整开发工程包

> 用途：在新电脑上用 **WorkBuddy**（或任意 AI 开发工具）直接打开此目录即可继续开发，记忆自动加载。
> 版本基线：**v1.93（1.93.2026.105-1118）** ｜ 最近更新：2026-10-05 ｜ 仓库：GitHub 私有库

---

## 目录结构

```
NAS-SSH-Client-dev-kit/
├─ README.md                       ← 本说明（先看这个）
├─ NAS-SSH-Client-功能介绍-v1.34.docx ← 对外功能说明（v1.34 时代，待更新）
├─ source/                         ← 真正的源码（改这里）
│  ├─ main.py       入口：本地 HTTP 服务 + WebView2 窗口 + WindowApi(js_api) + 端点路由
│  ├─ ssh_core.py   SSH/SFTP(asyncssh)：多IP重试/账号预检/SFTP降级/设备信息/SMART/
│  │                 服务监控/LVM 快照/BTRFS balance/bcache 卸载
│  └─ public/       前端（index.html / css\style.css / js\app,device,sftp,tool,status,terminal.js）
├─ extracted/                     ← 手术重建脚本（rebuild_v135~vNNN.py，逐代继承）
│  └─ _local/       ⚠ 本地专用：含测试机凭据的一次性诊断脚本，git 忽略，严禁入库/外发
├─ base/
│  └─ ugreen-NAS-SSH-Client-v1.34.exe  ← 1407 历史基底 exe（手术重建链源头，只读不更新）
└─ .workbuddy/      ← WorkBuddy 本地记忆（git 忽略）
```

> 正式 exe 与历史版本不在库内：`Desktop\workbuddy\ugreen-NAS-SSH-Client.exe` / `backup\`。
> 每代 rebuild 脚本 `SRC_EXE` 指向**上一版正式 exe**——换机开发时从 GitHub Release 或同事处取最新 exe 作基底。

---

## 团队协作与分支规范

**仓库为私有库，仅供内部同事协作。**

### 分支模型

- `main` — 稳定线：每个**已部署验证**的版本（vNNN）合入一次，commit/tag 以版本号命名（如 `v1.93`）
- `dev` — 日常开发线：个人功能分支从 `dev` 拉出，完成后 PR 回 `dev`；`dev` 验证部署通过后合入 `main` 并打 tag
- 个人分支命名：`feat/<特性>`（如 `feat/sftp-search`）、`fix/<问题>`（如 `fix/drag-jitter`）

### 日常流程

```
git checkout dev && git pull
git checkout -b feat/your-feature     # 从 dev 拉个人分支
# ... 改 source/、新增 rebuild_vNNN.py（复制上一代改版本号与断言）...
git commit -m "vNNN: 一句话说明"
# push 后发 PR → 审核后合入 dev
```

### 铁律（每位协作者必读）

1. **版本号只增不减**：新版本 = 复制上一代 `rebuild_vNNN.py` 改版本号 + 增量断言，版本串等长 patch
2. **不重新打包**，手术重建；PYZ flag=0 条目绝不压缩；main 在 CArchive 顶层条目
3. **交付 exe 文件名必须 `ugreen` 开头**（公司安全策略，否则静默秒退）
4. **严禁提交任何凭据**（测试机 IP/账号/密码）——一次性诊断脚本放 `extracted/_local/`（git 已忽略）；提交前自查 `git diff --staged | grep -E "Nas|密码|password"`
5. 每个版本的改动说明写进 rebuild 脚本 docstring（这就是版本日志）

---

## 在新电脑继续开发

1. `git clone` 本仓库（或从 portable 包恢复）。
2. **取最新基底 exe**：向维护者要最新正式 exe（或 GitHub Release 附件），放到任意路径，下代 rebuild 脚本的 `SRC_EXE` 指向它。
3. 环境要求：Python 3.13.x + PyInstaller 6.11.1（仅用其 CArchiveReader/Writer）+ Windows/WebView2。
   参考依赖：asyncssh + aiohttp + pywebview 全套（requirements 见下）。
4. 改 `source/` 后复制最新 `rebuild_vNNN.py` 为新一代，改 `SRC_EXE`/`DST_EXE`/版本号/断言，运行重建。
5. 部署三件套：正式 exe → `backup\` 归档 → 工具目录版本归档（8 个上限删最旧）。
6. **启动验证必须查窗口标题 / /api/version**，不能只看进程存活。

## 核心约束速记

- **手术重建三类**：前端文件 / PYZ 内库模块 / CArchive 顶层 main 条目；`PYZ-00.pyz` flag=0 不压缩。
- **main 模块位置**：CArchive 顶层独立条目（不在 PYZ），flag=1 zlib(marshal)。
- **版本号**：二进制等长 UTF-16-LE 原地 patch；校验 regex 用 `1\.[0-9]+\.2026\.`。
- **窗口移动/缩放/拖动**：只信自研 SetWindowPos 路径（pywebview JS 拖动不可靠）。
- **冒烟前先查 3000~3004 端口残留实例**（残留旧实例会让新 exe 激活旧窗口退出）。
- 杀进程用 PowerShell `Stop-Process`（部分机器 wmic/tasklist 受限）。
