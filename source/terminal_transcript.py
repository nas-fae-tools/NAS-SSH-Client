"""Build a readable command/output transcript from remote PTY echo only."""
import re
import unicodedata

# Remove styling, terminal titles, character-set changes and control strings.
# Keep cursor/line editing instructions until their effect has been applied.
_DECORATION = re.compile(
    r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|\Z)|\x1b[P^_X][^\x1b]*(?:\x1b\\|\Z)'
    r'|\x1b\[[0-9:;]*m|\x1b[()][0-~]|[\x00-\x06\x0b\x0c\x0e-\x1a\x1c-\x1f\x7f]')
_EDITOR = re.compile(r'\x1b\[\?2004([hl])')
_TOKEN = re.compile(r'\x1b\[([0-?]*)([ -/]*)([@-~])|\x1b[@-Z\\-_]|[^\x07\x08\x09\r\n\x1b]+|.', re.S)
_PROMPT = re.compile(r'^.{0,512}?[#$>%❯] ')
# A progress indicator that only moves the cursor must not allocate a gigantic row.
_MAX_GAP = 4096


class _EditRows:
    """Mutable display cells for one editing interval. Never rewind into earlier output."""
    def __init__(self):
        self.rows = [[]]
        self.y = self.x = 0

    @property
    def row(self):
        return self.rows[self.y]

    def write(self, text):
        cells = self.row
        pos = self.x
        if pos > len(cells):
            cells.extend([' '] * (pos - len(cells)))
        values = []
        if text.isascii():
            values = list(text)
        else:
            for char in text:
                if unicodedata.combining(char) or char in ('\ufe0e', '\ufe0f'):
                    prev = values if values else cells
                    k = len(values) if values else pos
                    if k:
                        k -= 1
                        if k and prev[k] == '':
                            k -= 1
                        prev[k] += char
                        continue
                values.append(char)
                if unicodedata.east_asian_width(char) in ('W', 'F'):
                    values.append('')  # trailing cell of a wide glyph
        end = pos + len(values)
        if 0 < pos < len(cells) and cells[pos] == '':
            cells[pos - 1] = ' '
        if end < len(cells) and cells[end] == '':
            cells[end] = ' '
        cells[pos:end] = values
        self.x = end

    def csi(self, params, operation):
        if params and not (params.isascii() and params.isdigit()):
            return
        arg = min(99999, int(params[:6])) if params else 0
        step = arg or 1
        cells, x = self.row, self.x
        if operation == 'K':
            if arg == 0:
                del cells[x:]
            elif arg == 1:
                end = min(len(cells), x + 1)
                cells[:end] = [' '] * end
            elif arg == 2:
                cells.clear()
        elif operation == 'P':
            del cells[x:x + step]
        elif operation == '@' and x < len(cells):
            # At EOL the following characters already overwrite blank cells.
            cells[x:x] = [' '] * min(step, _MAX_GAP, max(0, self.limit - len(cells)))
        elif operation == 'X':
            end = min(x + step, len(cells))
            if end > x:
                cells[x:end] = [' '] * (end - x)
        elif operation in ('C', 'a', 'G', '`'):
            target = x + step if operation in ('C', 'a') else step - 1
            self.x = min(target, max(len(cells), _MAX_GAP))
        elif operation == 'D':
            self.x = max(0, x - step)
        elif operation in ('A', 'F', 'B', 'E'):
            if operation in ('A', 'F'):
                self.y = max(0, self.y - step)
            else:
                self.y = min(len(self.rows) - 1, self.y + step)
            self.x = 0 if operation in ('E', 'F') else min(x, max(len(self.row), _MAX_GAP))

    def render(self, text):
        self.limit = len(text) + _MAX_GAP
        for token in _TOKEN.finditer(text):
            value = token[0]
            if token[3]:
                if not token[2]:
                    self.csi(token[1], token[3])
            elif value == '\n':
                self.y += 1
                if self.y == len(self.rows):
                    self.rows.append([])
                self.x = 0
            elif value == '\r':
                self.x = 0
            elif value == '\b':
                self.x = max(0, self.x - 1)
            elif value == '\t':
                self.x = min((self.x // 8 + 1) * 8, max(len(self.row), _MAX_GAP))
            elif value not in ('\x07', '\x1b') and not value.startswith('\x1b'):
                self.write(value)
        return [''.join(cells) for cells in self.rows]


def _output(text):
    text = text.replace('\r\n', '\n').replace('\x07', '')
    if not any(c in text for c in ('\r', '\b', '\x1b')):
        return text
    result = []
    for line in text.split('\n'):
        line = line.lstrip('\r')
        if any(c in line for c in ('\r', '\b', '\x1b')):
            line = _EditRows().render(line)[0]
        result.append(line)
    return '\n'.join(result)


def _editor(text, closed):
    # Keep unsolicited output after an interrupted prompt (broadcasts, SSH
    # reconnect notes). A bracketed-paste switch alone is not proof of a shell.
    lines = _EditRows().render(text)
    prompt = _PROMPT.match(lines[0])
    if not prompt:
        return '\n'.join(lines)
    prefix = prompt[0]
    indices = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    keep = []
    for start, end in zip(indices, indices[1:]):
        between = lines[start + 1:end]
        # Readline lists candidates in columns (or on a series of single-token
        # lines) then redraws the identical prompt. Keep interleaved messages.
        column_listing = any(re.search(r'\S(?:  +|\t)\S', line) for line in between)
        raw_lines = text.split('\n') if between else []
        rang_bell = start < len(raw_lines) and '\x07' in raw_lines[start]
        if not (column_listing or rang_bell):
            keep.extend(between)
            continue
        for line in between:
            # Preserve ambiguous output rather than classifying arbitrary words
            # from an asynchronous notice as completions.
            candidate = (re.search(r'\S(?:  +|\t)\S', line) or
                         (rang_bell and len(line.split()) == 1))
            if line.strip() and not candidate:
                keep.append(line)
    final = indices[-1]
    rest = lines[final + 1:]
    if closed:
        # A multi-row redraw can erase the former continuation rows.
        if re.search(r'\x1b\[[0-9]*A', text):
            while rest and not rest[-1]:
                rest.pop()
            if text.endswith('\n'):
                rest.append('')
        command = lines[final]
        if command.endswith('^C') and not text.endswith('\n'):
            command = prefix + '^C'
        keep.append(command)
    if not closed and len(rest) == 1 and rest[0] == '':
        rest.clear()
    return '\n'.join(keep + rest)


def transcript(text, *, with_blocks=False):
    text = _DECORATION.sub('', text)
    if '\x1b[?2004' not in text:
        rendered = _output(text)
        # Old shells without bracketed paste: only recognize a conventional
        # user@host prompt, never arbitrary output containing '$' or '#'.
        lines = rendered.split('\n')
        prompts = [i for i, line in enumerate(lines) if re.match(
            r'^(?:\[[\w.-]+@[\w.-]+ [^\]\r\n]{0,256}\]|[\w.-]+@[\w.-]+:[^\r\n ]{0,256})[#$] ', line)]
        blocks = [(i + 1, j) for i, j in zip(prompts, prompts[1:] + [len(lines)])]
        return (rendered, blocks) if with_blocks else rendered
    result = []
    start = 0
    editing = False
    line_count = 0
    output_start = None
    blocks = []
    for marker in _EDITOR.finditer(text):
        part = text[start:marker.start()]
        enable = marker[1] == 'h'
        rendered = _editor(part, closed=not enable) if editing else _output(part)
        result.append(rendered)
        line_count += rendered.count('\n')
        if enable and output_start is not None:
            blocks.append((output_start, line_count + bool(rendered and not rendered.endswith('\n'))))
            output_start = None
        if editing and not enable and any(_PROMPT.match(line) for line in rendered.split('\n')):
            output_start = line_count + (not rendered.endswith('\n'))
        editing, start = enable, marker.end()
    rendered = _editor(text[start:], closed=False) if editing else _output(text[start:])
    result.append(rendered)
    if output_start is not None:
        blocks.append((output_start, line_count + rendered.count('\n') + bool(rendered and not rendered.endswith('\n'))))
    rendered = ''.join(result)
    return (rendered, blocks) if with_blocks else rendered
