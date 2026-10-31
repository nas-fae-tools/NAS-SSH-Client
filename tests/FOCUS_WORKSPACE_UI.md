# 工作台浏览器回归

`focus_workspace_ui.cjs` 在 Chromium 中执行实际的 HTML、CSS、应用 JavaScript 和 xterm。仅 NAS HTTP/WebSocket、版本接口和 pywebview 原生窗口桥接使用隔离模拟；测试不会访问真实 NAS、下载更新或关闭正式客户端。

## 依赖与运行

使用已有 Node.js、Playwright 和 Chrome/Edge。脚本可以直接使用现成运行时，无需把机器路径写入生产代码。

```powershell
node tests/focus_workspace_ui.cjs --app-version 2.17 --update-version 2.18 --output-dir ../qa-source-2.17
```

指定独立依赖路径时：

```powershell
$qaNode = 'C:/path/to/node.exe'
$qaPlaywright = 'C:/path/to/node_modules/playwright'
$qaBrowser = 'C:/Program Files/Google/Chrome/Application/chrome.exe'
& $qaNode tests/focus_workspace_ui.cjs --playwright-module $qaPlaywright --browser-executable $qaBrowser --app-version 2.17 --update-version 2.18 --output-dir ../qa-source-2.17
```

也可使用环境变量 `PLAYWRIGHT_MODULE` 和 `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH`；命令行参数优先。未指定 Playwright 路径时，脚本依次尝试常规模块解析及 Node 运行时附近的依赖目录。未指定浏览器时优先使用 Playwright 的 Chromium，Windows 上找不到时尝试已安装的 Edge。

## 正式包验证

先从最终 EXE 提取全部 `public` 资源到独立目录，保留提取清单及 EXE 的 SHA256。不要使用源码文件覆盖提取结果。将 `--public-root` 指向该目录，再运行相同测试：

```powershell
& $qaNode tests/focus_workspace_ui.cjs --playwright-module $qaPlaywright --browser-executable $qaBrowser --public-root ../release-2.17-public --app-version 2.17 --update-version 2.18 --output-dir ../qa-release-2.17
```

版本参数为不带 `v` 的模拟接口值，用于标题显示和更新提醒回归；`2.18` 在此仅为测试用可更新版本，不表示线上已经发布。参数默认保留为 `2.16` / `2.17`，正式包 QA 必须显式填写对应版本。原生后端内置版本、PE 图标与包完整性由构建检查另行验证。

每次运行应使用新输出目录，避免遗留截图混入结果。只排查单个场景时可添加 `--scenario <报告中的场景名>`。完整验收不传该参数，需确认 19 个场景全部通过。

## 结果与覆盖范围

输出目录包含 `focus-workspace-qa.json` 和截图。报告记录实际 `publicRoot`、Node/浏览器版本、版本模拟值、接口/桥接调用、终端输入及列行变化、前端错误和外部请求违规。失败时返回非零退出码并保存失败截图。

19 个场景覆盖连接与重连、会话切换和拖动、终端回滚保留、空工作台、长名称及多终端、小窗口布局、文件传输与取消、设备和工具入口、设置保存及取消、全部主题、更新提醒、退出确认的主题与键盘行为。截图会等待提示消失和有限动画结束；退出确认截图保持初始“取消”焦点并移开鼠标。

连接失败场景还覆盖保存连接/新建连接的客户文案一致性、提示持续显示、复制成功、权限失败后的回退及复制失败反馈。剪贴板边界使用模拟，避免覆盖本机剪贴板。设备场景验证 CPU 与内存同卡、UPS 紧接其后、四种 UPS 状态，以及 900px/1400px 窗口中标签按钮边缘点击和键盘操作。

还需人工查看浅色/深色/Carbonfox、900px 窗口及长名称截图，确认边界、文字和点击目标没有遮挡。浏览器模拟通过不替代真实 NAS 联调或 pywebview 原生生命周期测试。

## 持续集成

`.github/workflows/ssh-client-regression.yml` 在现有 Python、Node 和启动浏览器回归之后执行工作台全部 19 组，并同时检查进程退出码、步骤结果和 JSON 中的场景数/成功状态。日志、JSON 和截图沿用原有上传策略。基底下载步骤对正式 v2.15、v2.15.1 和 v2.16 分别校验 SHA256，缺失或不符均不得跳过对应测试。

新增兼容性覆盖：模拟旧 IE 内核时显示 WebView2 恢复说明并隐藏工作台；模拟不支持 color-mix / 容器查询的 WebView2 时检查八种皮肤的实色边框与 28px 操作按钮。可加 `--device-scale-factor 1.25` / `1.5` / `2` 检查设备像素比例；这是 Chromium 模拟，不代替真实 Win10 多显示器 DPI 验证。

新增凭据回归覆盖新建连接、历史连接快捷连接与编辑、临时会话编辑、密码首尾空白及内部双空格、历史私钥保留，并检查全部皮肤下精简连接窗口的可操作性。
