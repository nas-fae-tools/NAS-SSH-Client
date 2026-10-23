# 绿联 NAS SSH 客户端 · 完整开发工程包

> 用途：在新电脑上用 **WorkBuddy**（或任意 AI 开发工具）直接打开此目录即可继续开发，记忆自动加载。
> 发布版本：**v2.10 / v2.11（局域网优先、匿名分享外网回落）** ｜ 最近更新：2026-10-14 ｜ 仓库：GitHub 私有库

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

## v2.10：局域网优先、匿名分享外网回落

2026-10-14 维护者授权 SSH 专用外网分享：`https://ug.link/kfnas-8800p/filemgr/share-download/?id=507fbf878365489e9125aa10db5d7502`。保留 LAN 默认源，LAN 清单有效即优先使用，不额外探测 WAN；LAN 检查失败后尝试分享。LAN 下载失败时，仅在分享清单产品、版本、路径、大小、哈希与说明全部一致且签名有效后，从空白临时文件重新下载，不拼接部分字节、不降级、不自动改用不同包。取消不触发回落。

`source/share_source.py` 每次重新发现固定设备别名的 cn 节点，建立内存匿名分享 Cookie 和单文件下载任务；只访问固定 SSH 分享与产品根，拒绝未知主机、重定向、登录页和超大响应。无需 NAS 用户登录，不持久化 Cookie 或临时下载任务，不使用 VPS；网页内部接口仍需维护，分享撤销或接口变更会明确失败，不关闭校验。

本轮按维护者授权继续同版覆盖 2.10/2.11 测试包，两版业务归档相同、latest 指向 2.11，首次外网测试需重新下载带分享支持的 2.10。外网只读分享不是开发者上传授权，上传接口未部署。分享目录不经过 Nginx 白名单；发布锁、临时文件和备份不得当作私有资料放在公开分享根，后续发布需使用根外暂存并先包后清单。


保留单文件便携版，不新增安装包，不配置、访问或发布 VPS。默认更新源为 `http://192.168.101.41:8788/ssh-client/`；`settings.json` 可用 `lan_update_source` 覆盖为局域网 IPv4 目录，`auto_update_check` 控制启动及每24小时检查。保留其它配置字段。旧 v2.09 没有更新能力，首次必须手动部署 v2.10；此后在「设置」检查、下载、确认「更新并重启」。后台仅提醒，检查失败不影响 SSH。启动后即使未打开设置，也会在发现新版时弹出「发现新版本」，提供「前往更新」和「稍后」；同一程序会话同一版本仅提示一次，关闭自动检查后不自动弹窗。「下载新版」使用与面板明显不同的蓝底白字，悬停、按下、键盘焦点及系统高对比度模式分别适配，不改变其它按钮或主题。

局域网 HTTP 清单必须通过 SSH 客户端独立公钥验签。`source/updater.py` 只含公钥，私钥由发布者在仓库外保管；不得临时换钥、关闭验签或把密码、私钥、NAS 测试凭据入库。清单固定字段 `product/version/package/size/sha256/notes/sig`，签名原文是 UTF-8 无 BOM 紧凑 JSON 数组 `[product,version,package,size,sha256,notes]`，ECDSA P-256/SHA-256，P1363 r‖s 共64字节后 Base64。产品为 `ugreen-nas-ssh-client`，包路径如 `2.10/ugreen-NAS-SSH-Client-v2.10.exe`。版本按数字段比较，`2.10` 高于 `2.09`；不做小数或字符串比较。

下载禁用环境代理及重定向，限制大小与超时，流式写 `.part`，复核长度、SHA-256、PE FileVersion 与产品描述。更新前禁止新增 NAS 请求，等待在途请求完成；快照合并、清理及状态未知、已知 BTRFS 平衡未结束时拒绝交接。手动终端命令无法追踪，用户必须确认已安全完成。更新不会取消或重跑 NAS 命令。

独立助手先捕获当前冻结客户端及同文件父进程句柄，再交接就绪；主程序关闭 SSH、等待连接退出并确认配置落盘，提交后正常关窗。助手等待全部旧进程退出才备份与原子替换，重启并验证真实窗口 loaded、版本、完整文件及持续存活。全部健康校验通过后，只清理本次更新生成且旧版哈希/版本一致的 `ugreen-NAS-SSH-Client.exe.<32位随机标识>.bak`（版本文件名形式同样按当前目标精确匹配），不按通配符扫描删除历史备份。清理被占用或身份异常时保留并记录中文日志，不能因此停止已成功运行的新客户端或回滚。失败只结束助手自己启动的新进程树，确认退出后恢复旧 EXE，保留备份与日志，旧版须手动重新打开。无法确认进程树退出则拒绝覆盖回滚。日志在数据目录 `updates/handoff-*/update.log`，旧 EXE 备份位于原 EXE 旁。

### 发布签名与AI/换机接续

**后续 AI 必须先读本 README，再运行 `release_key.py --check`，检查通过后才能准备签名发布。** 不靠对话记忆、不遍历个人目录、不猜测历史输出目录，也不导入 `source/main.py`。检查失败就停止发布；不得重新生成私钥、替换客户端公钥或关闭验签来重建信任链。

原发布私钥已在本机**复制（不是移动）**到以下用户固定位置，原件不自动丢弃；原件与安全备份由维护者自行保管。当前副本 ACL 限当前用户和 SYSTEM，后续人工迁移也须保持最小读取权限。

```text
Path.home() / '.workbuddy/release-keys/ugreen-nas-ssh-client/update-signing.pem'
Windows：%USERPROFILE%/.workbuddy/release-keys/ugreen-nas-ssh-client/update-signing.pem
```

此约定跨用户名适用，不写死某个用户的绝对路径；不同用户的 `Path.home()` 不同，**不会自动共享或找到其他账号的文件**。`extracted/release_key.py` 的 `resolve_signing_key(explicit=None)` 按以下顺序只选择一个位置，再只读验证：

1. 显式路径（Python 函数的 `explicit` 或检查 CLI 的 `--signing-key`）。
2. 环境变量 `UGREEN_SSH_SIGNING_KEY`（自定义原私钥文件路径）。
3. 上述当前用户固定路径。

已选择的路径不存在、不可读、格式错误、非 ECDSA P-256 或公钥不匹配时直接失败，**不回落到其它位置**。空的显式路径或空环境变量也视为配置错误。工具使用 `cryptography` 导出 DER SPKI 的 Base64，与通过 `importlib` 读取的 `source/updater.py:PUBLIC_KEY` 严格比较；CLI 不允许指定替代公钥。需先安装 `cryptography` 依赖。

在仓库根目录执行只读检查（不会签名、生成密钥、修改文件或打印私钥）：

```bash
python -B extracted/release_key.py --check
python -B extracted/release_key.py --check --signing-key '<原发布私钥路径>'
```

成功只打印 `resolved_path` 和 `public_key_sha256`（DER SPKI 公钥的 SHA-256 十六进制指纹），错误不输出私钥内容或底层解析详情。PowerShell 自定义位置示例：

```powershell
$env:UGREEN_SSH_SIGNING_KEY = '<原发布私钥路径>'
python -B extracted/release_key.py --check
```

本工具是独立预检入口，**没有改动现有构建脚本的参数行为**；现有构建/签名命令仍需将检查成功的 `resolved_path` 显式传给 `--signing-key`，不要假定它们已自动读取此环境变量。

**private/public 分离**：仓库只保留客户端公钥常量和定位/检查逻辑，没有发布私钥。`.gitignore` 防止 `*.pem`、`*.key`、`.release-secrets/`、`release-keys/` 被误加入 Git，不影响 `source/updater.py` 的公共常量；不得把私钥写进源码、README、日志、EXE、GitHub Release 或提交记录。

**换机或换账号必须人工安全迁移原私钥文件**：经维护者授权，通过安全渠道复制到新用户固定路径（或设置自定义环境变量），设置最小权限，再运行只读检查。GitHub 仓库、开发包、路径约定或环境变量配置**不能自动找回私钥内容**。保留原件与受控备份，不因已复制就自动删除旧文件；若缺少原私钥，联系维护者恢复，停止签名发布，勿生成替代密钥。仓库说明可供下一位 AI 接续，但不能代替私钥的安全保管。

### 构建与发布

仍采用手术重建，继承经 SHA-256 验证的正式 v2.09 基底、依赖和 bootloader，新增模块写入 PYZ；不重新打包。v2.10 起通过 Windows VERSIONINFO 资源更新真实日期与数值版本，允许日期长度变化，保护其它资源和归档；不再要求版本字符串等长。Python 3.13、PyInstaller 6.11.1 从隔离环境提供。

```bash
python -B extracted/rebuild_v210.py --base '<正式v2.09基底>' --output-dir '<独立产物目录>' --signing-key '<库外PEM私钥>'
python -B -m unittest discover -s tests
python -B tests/verify_frozen_update.py --signing-key '<库外PEM私钥>' --launch-mode plain --env-mode native
```

未提供私钥只生成 `latest.unsigned.json`，不能发布。真实窗口验收需在交互桌面独立运行，并使用独立 mutex、标题与 APPDATA；不得停止用户正在操作的客户端。测试 fixture、临时签名清单和故障包禁止发布。正式构建应先完成 dev 审查及实测，用户授权后才合 main。

NAS Nginx 已增加 SSH 产品目录；首次部署或迁移时必须先备份配置，增加精确 `/ssh-client/latest.json` 与版本包规则，测试配置后重载容器；保留非root、只读、GET/HEAD、拒目录与写入，不影响 `/nasdiag/`。发布根为 `\\192.168.101.41\docker\nasdiag-updates-lan\data\ssh-client`，首次须创建该独立目录。只读 URL 与 SMB 路径不能混用。

```bash
python -B extracted/publish_lan_v210.py --package '<最终EXE>' --manifest '<签名latest.json>' --directory '<已有LAN产品发布根>'
```

发布脚本先验证签名/PE/哈希，临时包回读后原子就位，再原子切换清单；同版不同哈希拒绝覆盖、不降级 latest，保留历史与旧清单。上线后以真实 LAN 源完成 GET/HEAD、整包下载验签和更新识别；文件复制、dev 提交或本地产物不代表 LAN 已上线。

### v2.10 → v2.11 升级验证版本

维护者授权同时发布 v2.10 和 v2.11：功能、Python/前端源码、依赖及完整 CArchive 字节相同；v2.11 仅提升 PE 版本资源、EXE 文件名与签名更新清单，两个 EXE 的 SHA-256 必然不同。`extracted/rebuild_v211.py` 从已验签的 v2.10 包构建，不重新编译业务代码，并强制验证完整归档字节不变。

```bash
python -B extracted/rebuild_v211.py --base '<已验证v2.10 EXE>' --manifest '<v2.10签名清单>' --output-dir '<已创建独立目录>' --signing-key '<库外PEM私钥>'
```

本机先部署 v2.10，LAN 保存两个版本包、`latest.json` 指向 v2.11，供用户手动点击升级。GitHub 私有 Release 各包含对应 EXE 与签名 `latest.json`；不配置 VPS，不自动替用户点击升级。v2.11 的清单说明明确其与 v2.10 功能相同，仅用于验证在线升级。

### 维护者发布规则（必须执行）

1. **启动主动提醒是正式产品行为**：启用自动检查后，程序启动发现新版应在未打开设置时主动弹窗；提供「前往更新」「稍后」，同一程序会话同版仅一次。关闭自动检查后不弹，不自动下载、断开 SSH 或重启。每次构建验证真实归档包含弹窗结构、逻辑与启动刷新，每次相关修改在独立交互桌面实测。
2. **直接升级到最新版**：数字版本高于当前时直接下载 `latest.json` 指向的完整包，不逐版安装；跨 minor/major 跳版均须保留版本、签名、长度、哈希、PE 和任务保护校验，禁止降级或同版自动重装。
3. **本机修复不能代替线上同步**：所有改动先 dev、备份与实测，经用户授权合 main 后，发布者必须从最新授权提交构建最终包，同步 GitHub Release 和 NAS/LAN 容器下载目录；程序、说明及签名清单必须一致。不能只换本机、只改源码或仅上传一端就称完成。当前 LAN 优先、SSH 专用匿名分享 WAN 回落，不配置或上传 VPS。
4. **先包后清单与独立验收**：旧包、清单、Nginx 配置先备份；临时包完整回读后原子就位，再原子清单。GitHub 授权完整下载、LAN 匿名 GET/HEAD 与生产客户端下载验签/哈希/PE分别验收，确认两端逐字节一致、`latest` 未降级、只读权限与其它产品规则不受影响。
5. **默认每次修复递增版本号**：同版不同哈希仍由常规发布脚本拒绝覆盖。仅本次维护者明确授权的 v2.10/v2.11 测试包替换例外：保留旧包和清单、记录授权与来源提交，再两端同步替换并重新签名验收，不修改或强推旧标签。后续同版覆盖须重新明确授权，不能将本次例外变成默认行为。
6. **缓存与信任保护**：本次测试包替换后 SSH 下载目录使用 `Cache-Control: no-store`，客户端生成签名清单 SHA-256 缓存键，防止命中旧包；已有客户端下载失败可重新检查再下载。清单仍强制有效签名，私钥不入库/EXE/发布说明，禁止关闭验签或临时更换公钥。下载查询参数由客户端生成，不接受清单中的任意 URL。
7. **测试分发保留同内容双版本**：本次修复后的 2.10/2.11 完整业务 CArchive 相同，仅 PE 版本资源、文件名与签名清单不同；LAN latest 为 2.11。已有旧 v2.11 不会同版自动重装，新功能以后走递增版本。
8. **main 强制走 PR（2026-10-15 起，含维护者）**：任何 main 变更必须通过 PR（dev→main）合并留痕，禁止本地直推 main——服务端硬保护受 GitHub 免费私有仓计划限制无法启用，以规则+本地 pre-push 钩子约束。发版流程：dev 审查与实测通过 → 用户授权 → 开 PR → 合并 → 打 tag + GitHub Release（exe+签名清单）→ 同步 NAS/LAN 容器源，两端 sha256 一致后验收。

### 外网通道验证（尚未接入产品）

`extracted/probe_uglink_updates.py` 是只读外网探针，固定设备别名与应用端口，从官网实际使用的公开节点查询发现当前 `cn`，严格限制返回的 alias/domain、响应大小和 HTTPS 目标。不跟随登录或未知重定向，不登录、上传或改 NAS。网页内部查询接口不是已承诺稳定的开放 API，失效须重新核对官网流程，不能枚举其它用户设备。

```bash
python -B -m unittest discover -s tests -p test_uglink_probe.py
python -B extracted/probe_uglink_updates.py --output '<已有父目录下的结果JSON>'
```

2026-10-13 实测解析到 `cn73`，但公开容器更新清单返回 `authentication_required`（302 到 NAS 登录页），未获取外网整包。官方知识中心 [Docker 容器远程访问](https://support.ugnas.com/detail/article/zh-CN/715) 要求使用 UGREENlink ID 登录系统；不将探针执行成功表述为外网更新或上传已开通。

上述限制描述 Docker 外网管理入口，不是用户主动授予读权限的文件夹分享。2026-10-14 已按维护者授权接入 SSH 专用匿名下载分享，固定分享范围内正常访问，不给普通客户端内置 NAS 管理员凭据，不修改系统网关绕过登录。开发者上传应使用独立最小权限发布服务与可撤销凭据、签名校验及原子发布；不能通过放开只读 Nginx 的任意 PUT 实现。目前没有部署上传接口，也没有对外发布新功能版本。
