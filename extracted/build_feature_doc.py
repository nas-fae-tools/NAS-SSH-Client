# -*- coding: utf-8 -*-
"""生成绿联 NAS SSH 客户端功能介绍 Word 文档"""
from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

ACCENT = RGBColor(0x00, 0x7A, 0xFF)      # UGREEN 蓝
DARK = RGBColor(0x22, 0x22, 0x22)
GREY = RGBColor(0x66, 0x66, 0x66)

doc = Document()

# 默认正文字体（中英文）
style = doc.styles["Normal"]
style.font.name = "Microsoft YaHei"
style.font.size = Pt(10.5)
style.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

def set_heading_color(p, color=ACCENT):
    for r in p.runs:
        r.font.color.rgb = color

def add_title(text):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(text)
    r.font.size = Pt(22)
    r.font.bold = True
    r.font.color.rgb = ACCENT
    r.font.name = "Microsoft YaHei"
    r.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    return p

def add_sub(text):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(text)
    r.font.size = Pt(11)
    r.font.color.rgb = GREY
    return p

def h1(text):
    p = doc.add_heading(level=1)
    r = p.add_run(text)
    r.font.color.rgb = ACCENT
    r.font.size = Pt(15)
    r.font.name = "Microsoft YaHei"
    r.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    return p

def h2(text):
    p = doc.add_heading(level=2)
    r = p.add_run(text)
    r.font.color.rgb = DARK
    r.font.size = Pt(12.5)
    r.font.name = "Microsoft YaHei"
    r.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    return p

def bullet(text, bold_lead=None):
    p = doc.add_paragraph(style="List Bullet")
    if bold_lead:
        r = p.add_run(bold_lead)
        r.font.bold = True
        p.add_run(text)
    else:
        p.add_run(text)
    return p

def shade_cell(cell, hexcolor):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hexcolor)
    tcPr.append(shd)

# ---------- 封面 ----------
add_title("绿联 NAS SSH 客户端")
add_sub("功能介绍 · 当前版本 v1.34（2026-08-27 更新）")
add_sub("适用对象：NAS 硬件 / 存储 / 网络 / 系统运维人员")

doc.add_paragraph()

# ---------- 1. 软件概述 ----------
h1("一、软件概述")
p = doc.add_paragraph()
p.add_run("绿联 NAS SSH 客户端是一款面向绿联（UGREEN）NAS 设备的本地桌面运维工具，"
          "集 SSH 终端、SFTP 文件传输、设备信息查看、快照管理于一体。"
          "程序采用无边框桌面窗口（pywebview + WebView2 内核）承载 Web 操作界面，"
          "单实例运行，内置端口自动回退（3000→3004）与窗口拖动、任务栏交互等原生体验优化。")
bullet("，左侧管理已保存连接，右侧为终端 / 文件 / 设备信息 / 工具面板等工作区。", bold_lead="界面布局")
bullet("，所有配置、日志统一存放在 %APPDATA%\\UGREEN\\NAS-SSH-Client\\ 目录，便于排障。", bold_lead="数据位置")
bullet("，仅允许本地网络访问、账号权限不足等情况会给出明确中文提示，避免盲目排查。", bold_lead="故障友好")

# ---------- 2. 连接管理 ----------
h1("二、连接管理")
h2("2.1 新建 / 编辑连接")
bullet("支持 IP、端口、账号、密码或私钥 + 私钥口令的方式建立连接。")
bullet("新建连接弹窗提供「显示 / 隐藏密码」眼睛按钮，未验证时可切换明文核对输入。")
bullet("编辑已保存连接时隐藏密码显示按钮，避免他人直接查看已保存密码（仅新建时开放）。")
h2("2.2 已保存连接")
bullet("左侧列表展示所有已保存连接，点击即可发起连接。")
bullet("点击已保存连接时，界面右下角弹出「连接中」提示，连接成功后叠加「已连接」状态。")
bullet("编辑已保存连接：可载入原配置直接修改 IP / 端口 / 账号 / 密码后重连。")
h2("2.3 删除保护")
bullet("删除已保存连接需二次确认弹窗（UI 内弹窗，非顶部 toast）。")
bullet("设置中提供「删除提醒」开关，关闭后删除不再询问，照顾不同使用习惯。")
bullet("单实例检测：重复双击会激活已运行窗口而非开多个实例。")

# ---------- 3. SSH 终端 ----------
h1("三、SSH 终端")
bullet("内置终端，可直接执行命令、查看输出。", bold_lead="终端操作：")
bullet("连接时按顺序尝试目标主机多个 IP，提升弱网 / 多网卡环境成功率。", bold_lead="多 IP 重试：")
bullet("客户端握手时伪装为 OpenSSH 标识，规避部分服务器对非标准客户端的限制。", bold_lead="OpenSSH 标识伪装：")
bullet("22 端口等地址不可达时，连接超时从 30 秒缩短为 10 秒；TCP 层彻底连不上"
       "（如 Windows 信号灯超时）时直接跳过 OpenSSH 伪装重试，约 10 秒即给出结论，不再长时间卡住。", bold_lead="连接超时优化：")
bullet("若服务器返回 “This account is currently not available.”，立即提示"
       "「当前账号为普通用户，请改为管理员」，且不进入 SSH 连接、不反复重连刷屏。", bold_lead="账号可用性预检：")

# ---------- 4. 文件传输 ----------
h1("四、SFTP 文件传输")
bullet("单文件上传上限 256MB。", bold_lead="文件上限：")
bullet("上传进度基于真实 xhr.upload.onprogress，消除此前约 91% 卡顿假象。", bold_lead="真实进度：")
bullet("按会话缓存目录与文件列表，减少重复列举，提升浏览流畅度。", bold_lead="会话缓存：")
bullet("上传采用二进制流 + MD5 校验，保障大文件传输完整性。", bold_lead="MD5 校验：")
bullet("部分中继 / 嵌入式 SSH 服务不提供 SFTP 子系统时，不再拖垮整个连接："
       "SFTP 建立失败仅提示「SFTP 不可用」并自动切换为「终端视图」，终端与命令执行照常可用。", bold_lead="SFTP 降级保护：")

# ---------- 5. 设备信息 ----------
h1("五、设备信息")
bullet("设备信息栏内容支持双击复制，方便快速取用序列号 / 版本等信息。", bold_lead="双击复制：")
bullet("SSH 断开时停止刷新，保留最后一次正常内容，避免界面被清空。", bold_lead="断连保留：")
bullet("挂载点信息支持换行展示，长路径不再被截断挤压。", bold_lead="挂载点换行：")
bullet("存储空间每个挂载点额外显示文件系统类型（ext4 / btrfs / ntfs / exfat 等），便于判断存储介质特性。", bold_lead="文件系统类型：")

# ---------- 6. 工具面板 / 快照 ----------
h1("六、工具面板与快照")
bullet("快照列表以表格形式清晰展示，信息密度与可读性优化。", bold_lead="快照表格：")
bullet("缓存卷列表支持过滤，快速定位目标存储卷。", bold_lead="缓存卷过滤：")
bullet("对快照创建施加必要限制，防止误操作占用存储资源。", bold_lead="创建限制：")

# ---------- 7. 设置 ----------
h1("七、设置")
bullet("可调整侧边栏 / SFTP 面板宽度与终端字号，应用后提示「已应用」。", bold_lead="界面尺寸：")
bullet("删除提醒开关，按个人习惯启用或关闭删除二次确认。", bold_lead="删除提醒：")
bullet("配置文件（settings.json 等）与运行日志同目录存放，方便打包提交排障。", bold_lead="配置位置：")

# ---------- 8. 窗口与交互 ----------
h1("八、窗口与交互体验")
bullet("修复首次最大化「只移位不放大」的问题，最大化后窗口正确铺满。", bold_lead="最大化修复：")
bullet("任务栏图标点击实现「点一下最小化、再点还原」，行为与普通 Windows 窗口一致。", bold_lead="任务栏交互：")
bullet("删除确认等弹窗采用独立 UI 弹窗，交互清晰。", bold_lead="弹窗交互：")

# ---------- 9. 错误提示 ----------
h1("九、错误提示与排查")
bullet("返回 Permission denied 时提示「账号或密码错误」。", bold_lead="账号或密码错误：")
bullet("账号为普通用户不可用时提示「当前账号为普通用户，请改为管理员」。", bold_lead="账号权限不足：")
bullet("连接被服务器直接断开时，提示检查 NAS 控制面板「仅允许本地网络访问」设置，"
       "并给出具体操作路径。", bold_lead="本地网络访问：")

# ---------- 10. 版本记录 ----------
h1("十、版本更新记录")
records = [
    ("v1.0", "1407 原始内核基线（SSH 终端 + SFTP 基础）"),
    ("v1.1", "界面 flex-wrap 覆盖优化"),
    ("v1.2", "上传采用 MD5 二进制流"),
    ("v1.3", "SFTP 单文件上传上限 256MB"),
    ("v1.4", "上传真实进度，消除 91% 卡顿假象"),
    ("v1.5", "挂载点信息换行展示"),
    ("v1.6", "SFTP 按会话缓存"),
    ("v1.7", "设备信息双击复制"),
    ("v1.8", "修复首次最大化只移位不放大"),
    ("v1.9~1.10", "工具面板快照表格显示优化"),
    ("v1.11~1.17", "缓存卷过滤与快照创建限制"),
    ("v1.18", "SSH 多 IP 重试 + 伪装 OpenSSH 标识"),
    ("v1.19", "连接被关闭提示检查「仅允许本地网络访问」"),
    ("v1.20~1.21", "弹窗拖动尝试（已放弃，保留兼容）"),
    ("v1.22", "删除已保存连接二次确认弹窗"),
    ("v1.23", "设置增加「删除提醒」开关"),
    ("v1.24", "运行日志移入配置目录"),
    ("v1.25", "设置应用提示文案改为「已应用」"),
    ("v1.26", "断连保留设备信息最后一次内容"),
    ("v1.27", "任务栏图标点击最小化 / 还原"),
    ("v1.28", "点击已保存连接右下角「连接中」提示"),
    ("v1.29", "密码错误提示优化 + 新建连接密码显示/隐藏"),
    ("v1.30", "编辑已保存连接时隐藏密码显示按钮"),
    ("v1.31", "账号不可用预检 + 错误文案优化（账号或密码错误 / 普通用户提示）"),
    ("v1.32", "SFTP 子系统不可用时降级为终端视图，不再拖垮整个连接"),
    ("v1.33", "设备信息存储空间增加文件系统类型显示（ext4/btrfs/ntfs/exfat）"),
    ("v1.34", "22 端口等不可达地址连接超时从 30s 缩短为 10s，TCP 连不上跳过 OpenSSH 伪装重试"),
]
table = doc.add_table(rows=1, cols=2)
table.style = "Light Grid Accent 1"
table.alignment = WD_TABLE_ALIGNMENT.CENTER
hdr = table.rows[0].cells
hdr[0].text = "版本"
hdr[1].text = "主要变更"
for c in hdr:
    shade_cell(c, "007AFF")
    for par in c.paragraphs:
        for rr in par.runs:
            rr.font.bold = True
            rr.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
for ver, desc in records:
    row = table.add_row().cells
    row[0].text = ver
    row[1].text = desc

# 列宽
for row in table.rows:
    row.cells[0].width = Inches(1.3)
    row.cells[1].width = Inches(5.0)

doc.add_paragraph()
foot = doc.add_paragraph()
foot.alignment = WD_ALIGN_PARAGRAPH.CENTER
fr = foot.add_run("绿联 NAS SSH 客户端 · 功能介绍文档（v1.34）")
fr.font.size = Pt(9)
fr.font.color.rgb = GREY

OUT_ROOT = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-功能介绍-v1.34.docx"
OUT_KIT = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\NAS-SSH-Client-功能介绍-v1.34.docx"
doc.save(OUT_ROOT)
print("SAVED:", OUT_ROOT)
doc.save(OUT_KIT)
print("SAVED:", OUT_KIT)
print("段落数:", len(doc.paragraphs), "表格行数:", len(table.rows))
