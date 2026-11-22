/* 状态指示与告警提示 */
const Status = (() => {
  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      const previousFocus = document.activeElement;
      const input = document.createElement("textarea");
      input.value = text;
      input.setAttribute("readonly", "");
      input.style.cssText = "position:fixed;left:-9999px;top:0;";
      document.body.appendChild(input);
      input.select();
      try { return document.execCommand("copy"); }
      catch (_) { return false; }
      finally {
        input.remove();
        if (previousFocus && previousFocus.isConnected) previousFocus.focus({ preventScroll: true });
      }
    }
  }

  function toast(title, msg, type, duration, opts) {
    type = type || "info";
    const box = document.getElementById("toasts");
    const el = document.createElement("div");
    el.className = "toast " + (type === "err" ? "err" : type === "ok" ? "ok" : "");
    // v1.80：紧凑模式（如「SFTP 未连接」这类轻提示，视觉上小一号）
    if (opts && opts.compact) el.classList.add("compact");
    el.dataset.title = title; // 供 dismiss 按标题移除
    el.innerHTML =
      '<div class="t-title"></div><div class="t-msg"></div>';
    el.querySelector(".t-title").textContent = title;
    const msgEl = el.querySelector(".t-msg");
    msgEl.textContent = msg;
    // v1.83：正文为空时直接隐藏该行，提示收成单行小条
    if (!msg) msgEl.style.display = "none";
    if (opts && opts.copyText) {
      el.classList.add("copyable");
      const actions = document.createElement("div");
      actions.className = "t-actions";
      const copy = document.createElement("button");
      copy.type = "button";
      copy.className = "btn btn-sm";
      copy.textContent = "复制给客户";
      const feedback = document.createElement("span");
      feedback.className = "t-feedback";
      feedback.setAttribute("role", "status");
      copy.addEventListener("click", async () => {
        copy.disabled = true;
        const copied = await copyText(opts.copyText);
        if (copied && opts.closeOnCopy) {
          clearTimeout(el._timer);
          el.remove();
          return;
        }
        feedback.textContent = copied ? "已复制" : "复制失败，请选中文案复制";
        copy.disabled = false;
      });
      const close = document.createElement("button");
      close.type = "button";
      close.className = "btn btn-sm";
      close.textContent = "关闭";
      close.setAttribute("aria-label", "关闭排查建议");
      close.addEventListener("click", () => { clearTimeout(el._timer); el.remove(); });
      actions.append(copy, close, feedback);
      el.appendChild(actions);
    }
    box.appendChild(el);
    if (opts && opts.persistent) return el;
    const timer = setTimeout(() => {
      el.style.transition = "opacity .3s";
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 300);
    }, duration || 6000);
    el._timer = timer;
    return el;
  }

  function sshAccessHint() {
    // Both saved and new connections use the same customer-facing copy.
    dismiss("排查建议");
    const text = "您好，SSH 无法连接，请协助检查 NAS 设置：\n" +
      "1、打开「控制面板 → 终端机」，确认端口是否为 22，若非 22 端口请改为 22 后点击应用。\n" +
      "2、打开「控制面板 → 终端机 → 高级设置」，请确认「仅允许本地网络访问」已关闭，取消勾选后点击应用。";
    return toast("排查建议", text, "warn", 0, { copyText: text, persistent: true, closeOnCopy: true });
  }

  // v1.80：按标题立即移除提示（如「已连接」出现时关掉「连接中」，避免堆叠）
  function dismiss(title) {
    document.querySelectorAll('#toasts .toast').forEach((el) => {
      if (el.dataset.title === title) {
        if (el._timer) clearTimeout(el._timer);
        el.style.transition = "opacity .25s";
        el.style.opacity = "0";
        setTimeout(() => el.remove(), 250);
      }
    });
  }

  function setLocal(state, text) {
    const pill = document.getElementById("pill-local");
    const dot = pill.querySelector(".dot");
    dot.className = "dot " + (state === "ok" ? "dot-green" : state === "fail" ? "dot-red" : "dot-gray");
    pill.lastChild.textContent = " " + (text || "本地服务");
  }

  function setSessions(total, connected) {
    const pill = document.getElementById("pill-sessions");
    const dot = pill.querySelector(".dot");
    dot.className = "dot " + (total === 0 ? "dot-gray" : connected > 0 ? "dot-green" : "dot-amber");
    pill.lastChild.textContent = ` 会话：${connected}/${total}`;
  }

  return { toast, dismiss, copyText, setLocal, setSessions, sshAccessHint };
})();
// v2.22.3: const 声明不挂 window——snapshot.js/sftp.js 里 "if (window.Status && Status.toast)"
// 守卫永远为假，toast 全部静默（保存/清理成功失败均无任何反馈）。显式挂载修复。
window.Status = Status;
