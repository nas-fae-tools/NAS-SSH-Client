/* Shared connection input for new, saved, and temporary-session edit forms. */
((root) => {
  'use strict';
  const UNAVAILABLE = '当前网络无法连接后台管理系统，请手动解密填入连接串';
  const LABELS = /(^|[\s,，;；]+)((?:NAS[ \t]*)?(?:用户名|账号|帐号|账户|帐户|用户|密码|口令|username|password|passwd|account|login|user|pwd)|(?:SSH[ \t]*)?(?:远程访问识别码|远程识别码|识别码|连接串))[ \t]*[:：=][ \t]*/gim;
  // Missing separators are accepted at the start of a line only. A label-like
  // word inside a password must not turn the rest of that password into a field.
  const SPACED_LABEL = /^([ \t]*((?:NAS[ \t]*)?(?:用户名|账号|帐号|账户|帐户|用户|密码|口令|username|password|passwd|account|login|user|pwd)|远程访问识别码|远程识别码|识别码|(?:SSH[ \t]*)?连接串))[ \t]+/i;
  const JOINED_LABEL = /^([ \t]*((?:NAS[ \t]*)?(?:用户名|账号|帐号|账户|帐户|用户|密码|口令)|远程访问识别码|远程识别码|识别码|(?:SSH[ \t]*)?连接串))(?=[\x21-\x7e])/i;
  const CHAT_DATE = '(?:(?:20\\d{2})[-/.年])?\\d{1,2}[-/.月]\\d{1,2}日?';
  const CHAT_TIME = '(?:[01]?\\d|2[0-3]):[0-5]\\d(?::[0-5]\\d)?';
  const HORIZONTAL_SPACE = '[ \\t\\u00a0\\u202f\\u3000]';
  const CHAT_HEADER = new RegExp('^(.{1,200}?)' + HORIZONTAL_SPACE + '+(' + CHAT_DATE + ')' + HORIZONTAL_SPACE + '+(' + CHAT_TIME + ')$');
  const CHAT_TIMESTAMP = new RegExp('^(?:' + CHAT_DATE + HORIZONTAL_SPACE + '+)?' + CHAT_TIME + '$');

  function normalizeLabels(text) {
    return text.split('\n').map(line => {
      // A username is one token. This boundary also accepts “帐号alice，密码Secret”.
      // Only normalize the following password label; label-like words inside an
      // already identified password remain literal.
      line = line.replace(/^([ \t]*(?:NAS[ \t]*)?(?:用户名|账号|帐号|账户|帐户|用户|username|account|login|user)(?:[ \t]*[:：=][ \t]*|[ \t]+|(?=[\x21-\x7e]))[^\s,，;；]+)[\s,，;；]+((?:NAS[ \t]*)?(?:密码|口令|password|passwd|pwd))[ \t]*[:：=]?[ \t]*/i, '$1 $2:');
      // Preserve existing punctuation and values, including a password starting
      // with a colon or equals sign after an explicit separator.
      if (new RegExp('^' + LABELS.source, 'i').test(line)) return line;
      const match = line.match(SPACED_LABEL) || line.match(JOINED_LABEL);
      return match ? match[1] + ':' + line.slice(match[0].length) : line;
    }).join('\n');
  }

  function chatMessages(text) {
    // Some clipboard exports concatenate the message bodies and next headers.
    // Expand only recognizable sender/timestamp pairs, never arbitrary dates in passwords.
    const senderNames = new Set();
    const prefixHeader = new RegExp('^(.{1,200}?)' + HORIZONTAL_SPACE + '+(' + CHAT_DATE + ')' + HORIZONTAL_SPACE + '+(' + CHAT_TIME + ')', 'gm');
    for (const match of text.matchAll(prefixHeader)) senderNames.add(match[1].trim());
    for (const match of text.matchAll(/([^\s()（）]{1,80})\(\1\)(?=[ \t\u00a0\u202f\u3000]+\d)/g)) senderNames.add(match[0]);
    for (const sender of senderNames) {
      const escaped = sender.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const pattern = new RegExp(escaped + HORIZONTAL_SPACE + '+(' + CHAT_DATE + ')' + HORIZONTAL_SPACE + '+(' + CHAT_TIME + ')', 'g');
      text = text.replace(pattern, (_, date, time) => '\n' + sender + ' ' + date + ' ' + time + '\n');
    }
    let lines = text.split(/\r?\n/);
    const header = line => line.trim().replace(/\\$/, '').match(CHAT_HEADER);
    const headers = lines.filter(line => header(line));
    if (!headers.length) return null;
    // Markdown hard-break markers are removed only when the whole export
    // follows that convention: marked headers, marked blank lines, and every
    // preceding line marked. In ordinary chat text password backslashes stay.
    const last = lines.findLastIndex(line => line.trim());
    const marked = headers.every(line => line.trimEnd().endsWith('\\')) &&
      lines.some(line => line.trim() === '\\') &&
      lines.slice(0, last).every(line => !line.trim() || line.trimEnd().endsWith('\\'));
    if (marked) lines = lines.map((line, i) => i < last ? line.replace(/\\[ \t]*$/, '') : line);
    const messages = [];
    let message = {sender: '', lines: []};
    for (const line of lines) {
      const match = header(line);
      if (match) {
        if (message.lines.some(s => s.trim())) messages.push(message);
        message = {sender: match[1].trim(), lines: []};
      } else if (!CHAT_TIMESTAMP.test(line.trim())) message.lines.push(line);
    }
    if (message.lines.some(s => s.trim())) messages.push(message);
    return messages;
  }

  function target(host, port) {
    if (typeof host !== 'string' || !host || host !== host.trim() || host.length > 253) {
      throw new Error('连接串中的主机地址无效');
    }
    if (host.includes(':')) {
      if (!/^[\da-f:]+$/i.test(host)) throw new Error('连接串中的主机地址无效');
      try { new URL('http://[' + host + ']'); } catch (_) { throw new Error('连接串中的主机地址无效'); }
    } else if (!host.replace(/\.$/, '').split('.').every(s => /^[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?$/i.test(s))) {
      throw new Error('连接串中的主机地址无效');
    }
    if (!['string', 'number'].includes(typeof port) || !/^\d+$/.test(String(port)) || +port < 1 || +port > 65535) {
      throw new Error('连接串中的端口需为 1–65535');
    }
    return {kind: 'direct', host, port: +port};
  }
  function connectionString(host, port) {
    const value = target(host, port);
    return JSON.stringify({port: value.port, ip: value.host});
  }
  function isCode(value) {
    return value.length >= 32 && value.length <= 8192 && value.length % 4 !== 1 && /^[a-z\d+/_-]+={0,2}$/i.test(value);
  }
  function atom(value) {
    const match = value.match(/^(?:\[([\da-f:]+)\]|([^:\s]+))(?:[ \t\u00a0\u202f\u3000]*:[ \t\u00a0\u202f\u3000]*|[ \t\u00a0\u202f\u3000]+)(\d{1,5})$/i);
    if (match) return target(match[1] || match[2], match[3]);
    return isCode(value) ? {kind: 'remote', code: value} : null;
  }
  function extractObjects(text, found) {
    let cursor = 0, plain = '';
    for (let start = text.indexOf('{'); start !== -1; start = text.indexOf('{', start + 1)) {
      let depth = 0, quoted = false, escaped = false, end = start;
      for (; end < text.length; end++) {
        const char = text[end];
        if (quoted) {
          if (escaped) escaped = false;
          else if (char === '\\') escaped = true;
          else if (char === '"') quoted = false;
        } else if (char === '"') quoted = true;
        else if (char === '{') depth++;
        else if (char === '}' && --depth === 0) break;
      }
      if (end >= text.length) break;
      const fragment = text.slice(start, end + 1);
      if (!/"(?:ip|host|hostname)"\s*:/.test(fragment)) continue;
      const obj = JSON.parse(fragment);
      found(obj);
      plain += text.slice(cursor, start) + '\n';
      cursor = end + 1;
      start = end;
    }
    return plain + text.slice(cursor);
  }
  function parsePlain(raw, allowPositional = true) {
    const text = String(raw || '').trim();
    const credentials = {}, pieces = [], candidates = [];
    const incomplete = message => ({kind: 'incomplete', ...credentials, message});
    if (!text) return {kind: 'empty'};
    if (text.length > 20000) return incomplete('粘贴内容过长，请只保留一组连接信息');
    let plain;
    try {
      plain = extractObjects(text, obj => {
        candidates.push(target(obj.ip ?? obj.host ?? obj.hostname, obj.port ?? obj.ports));
        for (const [field, value] of [['username', obj.username ?? obj.user ?? obj.account], ['password', obj.password]]) {
          if (typeof value !== 'string') continue;
          if (credentials[field] !== undefined && credentials[field] !== value.trim()) {
            throw new Error('检测到多组账号信息，请每次粘贴一组连接信息');
          }
          credentials[field] = value.trim();
        }
      });
    } catch (error) { return incomplete(error.message); }
    plain = normalizeLabels(plain);
    const labels = Array.from(plain.matchAll(LABELS));
    pieces.push(plain.slice(0, labels[0]?.index ?? plain.length));
    for (let i = 0; i < labels.length; i++) {
      const label = labels[i];
      const key = label[2].replace(/\s+/g, '').replace(/^nas/i, '').toLowerCase();
      const value = plain.slice(label.index + label[0].length, labels[i + 1]?.index ?? plain.length);
      const credential = /^(用户名|账号|帐号|账户|帐户|用户|username|account|login|user)$/.test(key) ? 'username' :
        /^(密码|口令|password|passwd|pwd)$/.test(key) ? 'password' : null;
      if (!credential) { pieces.push(value); continue; }
      const lines = value.trim().split(/\r?\n/);
      const entry = (lines.shift() || '').trim();
      if (credentials[credential] !== undefined && credentials[credential] !== entry) {
        return incomplete('检测到多组账号信息，请每次粘贴一组连接信息');
      }
      credentials[credential] = entry;
      pieces.push(lines.join('\n'));
    }
    const remaining = pieces.join('\n').trim();
    if (/[{}]/.test(remaining)) return incomplete('连接串不完整，补全后会自动填入');
    const leftovers = [];
    const lines = remaining.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    if (allowPositional && !labels.length && !Object.keys(credentials).length) {
      // Once a JSON target is known, the other two lines are credentials, even
      // when a password happens to look like host:port or another base64 code.
      if (candidates.length === 1 && lines.length === 2) {
        return {...candidates[0], username: lines[0], password: lines[1]};
      }
      const positional = lines.length === 3 ? lines : lines.length === 1 ? lines[0].split(/[ \t\u00a0\u202f\u3000]+/) : [];
      if (!candidates.length && positional.length === 3) {
        let first, last;
        try { first = atom(positional[0]); last = atom(positional[2]); } catch (_) {}
        if (last && !first) return {...last, username: positional[0], password: positional[1]};
        if (first && !last) return {...first, username: positional[1], password: positional[2]};
      }
    }
    // A long code copied with visual line wrapping remains a single code.
    if ((labels.length > 0 || !allowPositional) && lines.length > 1 && lines.slice(0, -1).every(s => /^(?:[a-z\d+/_-]{64}|[a-z\d+/_-]{76})$/i.test(s))
        && /^[a-z\d+/_-]+={0,2}$/i.test(lines.at(-1)) && isCode(lines.join(''))) {
      candidates.push({kind: 'remote', code: lines.join('')});
    } else {
      for (const line of lines) {
        let found;
        try { found = atom(line); } catch (error) { return incomplete(error.message); }
        if (found) { candidates.push(found); continue; }
        const words = line.split(/[ \t\u00a0\u202f\u3000]+/);
        if (allowPositional && words.length === 3) {
          const matches = words.map((word, index) => {
            try { return {value: atom(word), index}; } catch (_) { return {value: null, index}; }
          }).filter(item => item.value);
          if (matches.length === 1) {
            candidates.push(matches[0].value);
            leftovers.push(...words.filter((_, index) => index !== matches[0].index));
            continue;
          }
        }
        leftovers.push(line);
      }
    }
    const unique = [...new Map(candidates.map(value => [JSON.stringify(value), value])).values()];
    if (unique.length > 1) return incomplete('检测到多个连接地址或识别码，请每次粘贴一组连接信息');
    if (!unique.length) return incomplete('粘贴连接串或完整远程识别码后，自动识别填入');
    // Also accept the common three-line form: account, password, target (or target first).
    if (allowPositional && !Object.keys(credentials).length) {
      const pair = leftovers.length === 1 ? leftovers[0].split(/[ \t\u00a0\u202f\u3000]+/) : leftovers;
      if (pair.length === 2) {
        credentials.username = pair[0];
        credentials.password = pair[1];
      }
    }
    return {...unique[0], ...credentials};
  }

  // Recognize commentary only at the edges of a credential line. Never decode
  // entities throughout the pasted text: they can be literal password characters.
  const REPLY_PREFIX = /^(?:(?:这个是|这是|下面是)?(?:我的|这组)?(?:管理员|登录)?(?:账号密码|帐号密码|用户名和密码)(?:分别)?(?:是|为)?|(?:请|麻烦)?(?:你|您)?(?:先)?(?:用(?:这个|这组)?|试试(?:这个)?|试一下(?:这个)?))(?=[\s:：,，])[\s:：,，]+/u;
  const REPLY_SUFFIX = /(?:[ \t\u00a0\u202f\u3000]|[,，][ \t\u00a0\u202f\u3000]*)(?:麻烦|请)?(?:你|您)?(?:再|先)?(?:试试(?:看)?|试一下|试一试|登录(?:看看|试试|一下)|登一下|连一下|连接试试|帮忙看(?:看|一下)|看一下|看看|有问题(?:再)?联系我)(?:吧|哈|哦|呢)?[。！!～~]?(?:\s*(?:&#x0*20;|&#0*32;|&nbsp;))*$/iu;
  const USER_PASS_PAIR = /^([a-z_][a-z\d_.@-]{0,63})[ \t\u00a0\u202f\u3000]+(\S{1,1024})$/i;
  const LABELED_PAIR = /^(?:用户名|账号|帐号|账户|帐户)\s*(?:是|为|[:：=])?\s*([a-z_][a-z\d_.@-]{0,63})(?:\s+|\s*[,，;；]\s*)(?:密码|口令)\s*(?:是|为|[:：=])\s*(\S{1,1024})$/i;

  const SPOKEN_FIELD = /^(用户名|账号|帐号|账户|帐户|密码|口令)(?:是|为)\s*[:：]?\s*(\S.*)$/u;

  function normalizeReplyLines(body, allowBare) {
    const lines = body.trim().split(/\r?\n/);
    return lines.map(line => {
      const raw = line.trim();
      const core = raw.replace(REPLY_PREFIX, '').replace(REPLY_SUFFIX, '').trim();
      const annotated = core !== raw;
      const labeled = core.match(LABELED_PAIR);
      if (labeled) return 'username:' + labeled[1] + '\npassword:' + labeled[2];
      // “密码是 …” may be a separate reply. For an explicitly delimited
      // password, keep even note-like words and spaces as originally pasted.
      const field = core.match(SPOKEN_FIELD);
      if (field) return field[1] + ':' + field[2];
      if (!annotated && !(allowBare && lines.length === 1)) return line;
      const pair = core.match(USER_PASS_PAIR);
      // The original short numeric host/port syntax wins for unlabeled pairs.
      if (!pair || /^\d{1,5}$/.test(pair[2]) || /^(?:password|passwd|pwd|username|account|login)$/i.test(pair[1])) return line;
      return 'username:' + pair[1] + '\npassword:' + pair[2];
    }).join('\n');
  }

  function standaloneReplyCode(body) {
    const match = body.match(/^(\S+)(?:[ \t\u00a0\u202f\u3000]+[\p{Script=Han}，。！？、]{1,80})?$/u);
    return match && isCode(match[1]) ? match[1] : null;
  }

  // Only infer positions when a sender supplied a complete, bounded triple.
  // Keep the password out of parsePlain: punctuation in it is literal data.
  function connectionFromThreeReplies(replies) {
    if (replies.length !== 3) return null;
    const bodies = replies.map(reply => reply.lines.join('\n').trim());
    const codes = bodies.map(standaloneReplyCode);
    if (codes.filter(Boolean).length !== 1 || codes[1]) return null;
    const [username, password] = codes[0] ? bodies.slice(1) : bodies.slice(0, 2);
    if (!/^[a-z\d_][a-z\d_.@-]{0,63}$/i.test(username) || !/^\S{1,1024}$/u.test(password)) return null;
    const shortReply = /^(?:hello|hi|ok(?:ay)?|thanks?|yes|no|bye)$/i;
    if (shortReply.test(username) && shortReply.test(password)) return null;
    // Explicitly labeled values and extra connection targets keep their existing parsing rules.
    const parsed = parsePlain(normalizeReplyLines(password, true), false);
    if (parsed.username !== undefined || parsed.password !== undefined || parsed.kind !== 'incomplete') return null;
    return {kind: 'remote', code: codes[0] || codes[2], username, password};
  }

  function parse(raw) {
    let text = String(raw || '').trim();
    if (text.length > 20000) return {kind: 'incomplete', message: '粘贴内容过长，请只保留一组连接信息'};
    // Outside chat exports, strip Markdown continuation markers only when every
    // preceding nonblank line uses them. Do not strip a final password backslash.
    const rawLines = text.split(/\r?\n/), last = rawLines.findLastIndex(line => line.trim());
    if (last > 0 && rawLines.slice(0, last).filter(line => line.trim()).every(line => line.trimEnd().endsWith('\\'))) {
      text = rawLines.map((line, i) => i < last ? line.replace(/\\[ \t]*$/, '') : line).join('\n');
    }
    const messages = chatMessages(text);
    if (!messages) return parsePlain(normalizeReplyLines(text, false));
    const ambiguous = () => ({kind: 'incomplete', message: '聊天记录中的连接信息无法明确配对，请只保留同一组识别码、账号和密码'});
    const groups = [], bySender = new Map();
    const isTarget = value => value.kind === 'direct' || value.kind === 'remote';
    const identity = value => value.kind === 'remote' ? value.code : value.host + ':' + value.port;
    const repliesBySender = new Map();
    for (const message of messages) {
      if (!repliesBySender.has(message.sender)) repliesBySender.set(message.sender, []);
      repliesBySender.get(message.sender).push(message);
    }
    const triples = new Map();
    for (const [sender, replies] of repliesBySender) {
      const value = connectionFromThreeReplies(replies);
      if (value) triples.set(sender, {first: replies[0], value});
    }
    for (const message of messages) {
      const triple = triples.get(message.sender);
      if (triple) {
        if (message === triple.first) groups.push({sender: message.sender, value: triple.value});
        continue;
      }
      const raw = message.lines.join('\n').trim();
      const body = standaloneReplyCode(raw) || normalizeReplyLines(raw, true);
      const value = parsePlain(body, false);
      // A message with multiple targets or conflicting fields cannot be split
      // reliably. Never carry its partial credentials into another group.
      if (value.kind === 'incomplete' && /多组|多个|无效|不完整|需为/.test(value.message)) return ambiguous();
      let group = bySender.get(message.sender);
      if (isTarget(value) && group?.value && identity(group.value) !== identity(value)) group = null;
      if (!group) {
        group = {sender: message.sender, texts: [], value: null};
        groups.push(group); bySender.set(message.sender, group);
      }
      group.texts.push(body);
      const merged = parsePlain(group.texts.join('\n'), false);
      if (merged.kind === 'incomplete' && /多组|多个|无效|不完整|需为/.test(merged.message)) return ambiguous();
      if (isTarget(merged)) group.value = merged;
    }
    // Credentials sent by a different person do not silently join a target.
    if (groups.some(group => !group.value && (() => {
      const value = parsePlain(group.texts.join('\n'), false);
      return value.username !== undefined || value.password !== undefined;
    })())) return ambiguous();
    const choices = groups.filter(group => group.value).map(group => ({...group.value, sender: group.sender}));
    if (!choices.length) return ambiguous();
    if (choices.length === 1) {
      const {sender, ...value} = choices[0];
      return value;
    }
    return {kind: 'choice', choices, message: '检测到多组连接信息，请选择要填入的一组'};
  }

  async function api(action, data, signal) {
    const controller = new AbortController();
    const cancel = () => controller.abort();
    if (signal?.aborted) cancel();
    signal?.addEventListener('abort', cancel, {once: true});
    const timeout = setTimeout(cancel, 35000);
    try {
      const response = await fetch('/api/decoder/' + action, {
        method: data === undefined ? 'GET' : 'POST',
        headers: {'Content-Type': 'application/json', 'X-SSH-Decoder': '1'},
        body: data === undefined ? undefined : JSON.stringify(data), signal: controller.signal,
      });
      const result = await response.json();
      if (!response.ok || !result.ok) {
        const error = new Error(result.message || '内部系统操作失败，请重试');
        error.needLogin = result.need_login === true;
        error.unavailable = result.unavailable === true;
        throw error;
      }
      return result.data;
    } catch (error) {
      if (error.name === 'AbortError' && !signal?.aborted) throw new Error('操作超时，请检查本地服务后重试');
      throw error;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener('abort', cancel);
    }
  }
  let authentication = null;
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  function authenticate() {
    if (authentication) return authentication;
    authentication = (async () => {
      let state = await api('login', {});
      const deadline = Date.now() + 630000;
      while (!state.authenticated) {
        if (state.unavailable || state.state === 'error' || (!state.window_open && state.state !== 'login')) {
          const error = new Error(state.message || '认证已取消，可重新粘贴识别码或按 Enter 重试');
          error.unavailable = state.unavailable === true;
          throw error;
        }
        if (Date.now() > deadline) throw new Error('认证等待已结束，可重新粘贴识别码或按 Enter 重试');
        await delay(1000);
        state = await api('status');
      }
      return state;
    })().finally(() => { authentication = null; });
    return authentication;
  }
  let lastNetworkToast = 0;
  function notifyUnavailable() {
    if (Date.now() - lastNetworkToast < 1500) return;
    lastNetworkToast = Date.now();
    root.Status?.toast('后台管理系统', UNAVAILABLE, 'warn', 6000);
  }

  function attach({modal, input, host, port, username, password, result}) {
    let generation = 0, timer = null, request = null, phase = 'idle', destroyed = false, lastRaw = '';
    const open = () => !destroyed && modal.isConnected && modal.classList.contains('show');
    const say = (message, kind = '') => {
      result.className = 'parse-result' + (kind ? ' ' + kind : '');
      result.textContent = message;
    };
    const cancel = () => {
      generation++;
      clearTimeout(timer); timer = null;
      request?.abort(); request = null;
    };
    const current = job => open() && generation === job.id && input.value === job.raw;
    const fill = (value, remote = false) => {
      host.value = value.host;
      port.value = String(value.port);
      phase = 'ready';
      say((remote ? '✓ 已自动解密并填入：' : '✓ 已自动识别：') + value.host + ':' + value.port);
    };
    async function decode(job) {
      if (!current(job)) return;
      phase = 'pending';
      say('正在自动解密远程识别码…', 'hint');
      const controller = new AbortController();
      request = controller;
      try {
        let value;
        try { value = await api('decrypt', {encryptData: job.code}, controller.signal); }
        catch (error) {
          if (!error.needLogin || !current(job)) throw error;
          say('请在弹出的窗口中完成钉钉认证，成功后自动填入', 'hint');
          await authenticate();
          if (!current(job)) return;
          value = await api('decrypt', {encryptData: job.code}, controller.signal);
        }
        if (!current(job)) return;
        if (host.value !== job.host || port.value !== job.port) return;
        fill(target(value.host, value.port), true);
      } catch (error) {
        if (!current(job) || controller.signal.aborted) return;
        phase = 'error';
        if (error.unavailable) {
          say('可粘贴已解密连接串，或手动填写主机与端口', 'hint');
          notifyUnavailable();
        } else { say(error.message || '自动解析失败，可重新粘贴或手动填写', 'err'); }
      } finally {
        if (request === controller) request = null;
      }
    }
    function apply(value, raw, immediate) {
      for (const [field, element] of [['username', username], ['password', password]]) {
        if (value[field] !== undefined) element.value = value[field];
      }
      if (value.kind === 'direct') { fill(value); return; }
      phase = 'scheduled';
      say('已识别远程识别码，正在自动解析…', 'hint');
      const job = {id: generation, raw, code: value.code, host: host.value, port: port.value};
      timer = setTimeout(() => decode(job), immediate ? 0 : 350);
    }
    function changed(event, force = false) {
      if (!open()) return;
      const raw = input.value;
      if (raw === lastRaw && phase === 'pending') return;
      cancel(); lastRaw = raw;
      const value = parse(raw);
      if (value.kind === 'empty') { phase = 'idle'; say(''); return; }
      if (value.kind === 'choice') {
        phase = 'choice'; say(value.message, 'hint');
        const select = document.createElement('select');
        select.className = 'connection-choice';
        select.setAttribute('aria-label', '选择一组连接信息');
        const placeholder = document.createElement('option');
        placeholder.value = ''; placeholder.textContent = '请选择一组连接信息';
        select.append(placeholder);
        value.choices.forEach((choice, i) => {
          const option = document.createElement('option');
          option.value = String(i);
          option.textContent = [i + 1, choice.sender.slice(0, 60), choice.username,
            choice.kind === 'direct' ? choice.host + ':' + choice.port : '远程识别码'].filter(Boolean).join(' · ');
          select.append(option);
        });
        const id = generation;
        select.addEventListener('change', () => {
          if (!open() || id !== generation || input.value !== raw || select.value === '') return;
          const chosen = value.choices[Number(select.value)];
          cancel();
          // A selected group replaces all credentials, including missing fields,
          // so another group's password cannot remain in a previously used form.
          apply({...chosen, username: chosen.username ?? '', password: chosen.password ?? ''}, raw, true);
        });
        result.append(select);
        return;
      }
      if (value.kind !== 'direct' && value.kind !== 'remote') { phase = 'error'; say(value.message, 'hint'); return; }
      apply(value, raw, force || /insertFromPaste|insertFromDrop/.test(event?.inputType || ''));
    }
    const inputHandler = event => changed(event);
    const manualHandler = () => {
      cancel(); phase = 'manual';
      say('已使用手动填写的主机与端口');
    };
    const keyHandler = event => {
      if (event.key === 'Enter' && event.target.classList?.contains('connection-choice')) {
        event.stopImmediatePropagation();
        return;
      }
      if (event.key === 'Enter' && event.target === input && !event.shiftKey) {
        event.preventDefault(); event.stopImmediatePropagation();
        changed(event, true);
      }
    };
    input.addEventListener('input', inputHandler);
    host.addEventListener('input', manualHandler);
    port.addEventListener('input', manualHandler);
    modal.addEventListener('keydown', keyHandler, true);
    const observer = new MutationObserver(() => {
      if (!open()) { cancel(); phase = 'idle'; lastRaw = ''; }
    });
    observer.observe(modal, {attributes: true, attributeFilter: ['class']});
    return {
      reset() { cancel(); phase = 'idle'; lastRaw = ''; say(''); },
      canSubmit() {
        if (!input.value.trim() || phase === 'ready' || phase === 'manual') return true;
        root.Status?.toast('连接信息尚未就绪', '请等待自动解析，或手动填写主机与端口', 'info', 3000);
        return false;
      },
      destroy() {
        destroyed = true; cancel(); observer.disconnect();
        input.removeEventListener('input', inputHandler);
        host.removeEventListener('input', manualHandler);
        port.removeEventListener('input', manualHandler);
        modal.removeEventListener('keydown', keyHandler, true);
      },
    };
  }
  const exported = {parse, attach, connectionString};
  root.ConnectionInput = exported;
  if (typeof module === 'object' && module.exports) module.exports = exported;
})(typeof window === 'object' ? window : globalThis);

