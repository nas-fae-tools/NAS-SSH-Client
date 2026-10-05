/* 状态指示与告警提示 */
const Status = (() => {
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
    box.appendChild(el);
    const timer = setTimeout(() => {
      el.style.transition = "opacity .3s";
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 300);
    }, duration || 6000);
    el._timer = timer;
    return el;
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

  return { toast, dismiss, setLocal, setSessions };
})();
