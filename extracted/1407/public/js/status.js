/* 状态指示与告警提示 */
const Status = (() => {
  function toast(title, msg, type, duration) {
    type = type || "info";
    const box = document.getElementById("toasts");
    const el = document.createElement("div");
    el.className = "toast " + (type === "err" ? "err" : type === "ok" ? "ok" : "");
    el.innerHTML =
      '<div class="t-title"></div><div class="t-msg"></div>';
    el.querySelector(".t-title").textContent = title;
    el.querySelector(".t-msg").textContent = msg;
    box.appendChild(el);
    setTimeout(() => {
      el.style.transition = "opacity .3s";
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 300);
    }, duration || 6000);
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

  return { toast, setLocal, setSessions };
})();
