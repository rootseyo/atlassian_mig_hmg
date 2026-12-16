"""Convert exported Jira wiki/Markdown and real HTML content to ADF."""
from copy import deepcopy
import html
import re
from urllib.parse import urlsplit

from html_checkbox import checkbox_inputs_to_symbols
from markdown_adf import convert_markdown_document, convert_pipe_tables, markdown_to_adf, _slice


# 일부 원본은 Word/Office 에서 붙여넣어 <?xml ...?> 선언으로 시작한다. html.parser 로 파싱하는 것이 의도이고
# 선언은 아래에서 제거하므로, bs4 의 XMLParsedAsHTMLWarning (화면에 긴 경고가 반복 출력됨)은 끈다.
try:
    import warnings as _warnings
    from bs4 import XMLParsedAsHTMLWarning as _XMLParsedAsHTMLWarning
    _warnings.filterwarnings('ignore', category=_XMLParsedAsHTMLWarning)
except ImportError:      # bs4 4.11 미만 또는 미설치
    pass

_XML_DECLARATION = re.compile(r'<\?xml\b[^>]*>', re.I)


def safe_url(value):
    return bool(value) and not re.search(r'[\x00-\x20\x7f]', value) and urlsplit(value).scheme.lower() in ('', 'http', 'https', 'mailto', 'tel')


def color(value):
    value = value.strip().lower().replace('!important', '').strip()
    names = {'white': '#ffffff', 'black': '#000000', 'red': '#ff0000', 'yellow': '#ffff00',
             'blue': '#0000ff', 'green': '#008000', 'gray': '#808080', 'grey': '#808080'}
    if value in names:
        return names[value]
    if re.fullmatch(r'#[0-9a-f]{3}', value):
        return '#' + ''.join(c * 2 for c in value[1:])
    if re.fullmatch(r'#[0-9a-f]{6}', value):
        return value
    match = re.fullmatch(r'rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)', value)
    if match and all(0 <= int(x) <= 255 for x in match.groups()):
        return '#' + ''.join(f'{int(x):02x}' for x in match.groups())
    return None


_WIKI_ITEM = re.compile(r'^\s*#\s+')
# `# 항목` 은 번호 목록이 아니라 글자 `1. 항목` 으로 남긴다 (기록용). Markdown 이 다시 목록으로 만들지 않도록
# 점을 자리표시자로 두었다가 normalize() 에서 '.' 로 되돌린다.
_LIST_DOT = '\ue000'


def number_wiki_items(text, start=1):
    """Jira wiki `# item` -> plain text `N. item` (no list node), numbered from `start`. Returns (text, next number or 1).

    As real list nodes, a code block/table/image between items splits the text into separate chunks and each chunk
    restarts at 1 (Cloud shows `1. 1. 1.`). As literal numbers they stay correct; the caller passes the previous
    chunk's next number so numbering continues across the interruption.
    The number is only carried on when this chunk ends with a `#` item (or its continuation lines).
    """
    lines, number, in_list = text.split('\n'), start, False
    for index, line in enumerate(lines):
        if _WIKI_ITEM.match(line):
            lines[index] = _WIKI_ITEM.sub(f'{number}{_LIST_DOT} ', line)
            number, in_list = number + 1, True
        elif not line.strip():
            continue
        elif not in_list:
            number = 1
    last = next((line for line in reversed(lines) if line.strip()), '')
    ends_in_list = in_list and not (re.match(r'^\s*\d+\. ', last) is None and _is_block_break(last))
    return '\n'.join(lines), (number if ends_in_list else 1)


def _is_block_break(line):
    """A last line that clearly isn't part of a list item (heading, rule, quote)."""
    return bool(re.match(r'^\s*(h[1-6]\.|-{4,}\s*$|bq\.)', line))


def wiki_markdown(text, list_state=None):
    """Wiki markup -> Markdown. `list_state` ({'next': n}) numbers the first `#` item and is updated with the follow-up number.

    The state lives with the caller (one per document), so concurrent conversions never share it."""
    text = text.replace('{*}', '*')
    text = join_multiline_table_rows(text)
    # Jira wiki bold differs from CommonMark emphasis. Leave list bullets alone.
    text = re.sub(r'(?<!\*)\*(?![\s*])([^*\n]+?)(?<!\s)\*(?!\*)', r'**\1**', text)
    text = re.sub(r'\[([^\]\n|]+)\|(https?://[^\]\n]+)\]', r'[\1](\2)', text)
    text = re.sub(r'\[(https?://[^\]\n]+)\]', r'[\1](\1)', text)
    list_state = list_state if list_state is not None else {'next': 1}
    text, list_state['next'] = number_wiki_items(text, list_state['next'])
    # Jira wiki two backslashes (double backslash) is a line break. Markdown would turn it into one literal backslash, and a real
    # newline would split a table row, so keep a placeholder (U+2028) until normalize() makes hardBreaks.
    # `\\` at the end of a line is one break: its newline must not add a second one. `\\\\` (two breaks) is kept as two.
    text = re.sub(r'(?<!\\)((?:\\\\)+)(?!\\)[ \t]*(?:\r?\n(?![ \t]*\r?\n))?', lambda m: '\u2028' * (len(m.group(1)) // 2), text)
    return text


def join_multiline_table_rows(text):
    """위키 표 행은 `|` 로 끝날 때까지 이어진다. 셀 안에서 줄을 바꾼 행(`|a|b 첫줄\\n둘째줄|`)을 한 행으로 합친다.

    줄바꿈은 U+2028 자리표시자로 남겨 셀 안의 hardBreak 가 되게 한다. 빈 줄에서 끝나거나 `|` 로 끝나는 줄을
    끝내 못 찾으면 원문 그대로 둔다."""
    lines = text.split('\n')
    out, index = [], 0
    while index < len(lines):
        line = lines[index]
        stripped = line.rstrip()
        if stripped.lstrip().startswith('|') and not stripped.endswith('|'):
            end = index + 1
            while end < len(lines) and lines[end].strip() and not lines[end].rstrip().endswith('|'):
                end += 1
            if end < len(lines) and lines[end].strip() and end - index <= 20:
                out.append('\u2028'.join(part.rstrip('\r').strip() if i else part.rstrip('\r').rstrip()
                                         for i, part in enumerate(lines[index:end + 1])))
                index = end + 1
                continue
        out.append(line)
        index += 1
    return '\n'.join(out)


def _is_blank_paragraph(block):
    """내용이 없거나 공백/보이지 않는 글자뿐인 문단 (미디어·표시 가능한 글자·hardBreak 없음)."""
    if block.get('type') != 'paragraph':
        return False
    return all(item.get('type') == 'text' and not item.get('text', '').strip(' \t\r\n\xa0\u200b\u200c\ufeff')
               for item in block.get('content', []))


def _normalize_source_html(content: str) -> str:
    """Normalize checkboxes, broken </br>, unclosed <p>, and {code} blocks before parsing."""
    content = checkbox_inputs_to_symbols(content)
    # Jira template exports sometimes contain closing </br> tags and omit </p>
    # before the next paragraph. Normalize these before BeautifulSoup builds a
    # nested tree that can change the resulting ADF block order.
    content = re.sub(r'</br\s*>', '<br/>', content, flags=re.I)
    paragraph_tags = re.compile(r'<\s*(/?)\s*p\b[^>]*>', re.I)
    normalized, cursor, paragraph_open = [], 0, False
    for match in paragraph_tags.finditer(content):
        normalized.append(content[cursor:match.start()])
        if match.group(1):
            if paragraph_open:
                normalized.append('</p>')
                paragraph_open = False
        else:
            if paragraph_open:
                normalized.append('</p>')
            normalized.append(match.group(0))
            paragraph_open = True
        cursor = match.end()
    normalized.append(content[cursor:])
    if paragraph_open:
        normalized.append('</p>')
    content = ''.join(normalized)
    return re.sub(
        r'\{code(?::([^}\n]+))?\}(.*?)\{code\}',
        lambda m: '<pre data-language="' + html.escape(m[1] or '', quote=True) + '"><code>' + html.escape(m[2].strip('\n')) + '</code></pre>',
        content,
        flags=re.S,
    )


_BAR_WIDTH = re.compile(r'(?:^|;)\s*width\s*:\s*([\d.]+)\s*%', re.I)
_BAR_BACKGROUND = re.compile(r'background(?:-color)?\s*:\s*(#[0-9a-f]{3,8}\b|[a-z]+)', re.I)
_BAR_CELLS = 10       # 개수 방식을 쓸 수 없을 때(정수 아님·너무 큼) 비율 방식의 칸 수
_BAR_MAX_COUNT = 20   # 개수 방식 상한: 최댓값이 이보다 크면 네모가 너무 길어져 비율 방식으로 그린다
_BAR_FILL_COLOR, _BAR_TRACK_COLOR = '#0052cc', '#dfe1e6'


def _bar_color(style, default):
    match = _BAR_BACKGROUND.search(style or '')
    return color(match.group(1)) if match and color(match.group(1)) else default


def _bar_chart_row(item):
    """CSS 막대 그래프 한 줄(<li>): 이름 span(들) + 개수 span + 막대 트랙 div(안쪽 div 의 width:N%).

    ADF 에는 레이아웃/크기 CSS 가 없어 막대가 사라지고 이름과 개수가 붙어 버린다 ('EXP-001'+'2' -> 'EXP-0012').
    구조가 맞으면 (이름 노드들, 개수 span, 비율%, 막대색, 트랙색) 을, 아니면 None 을 돌려준다."""
    fill = item.find('div', style=lambda s: bool(s and _BAR_WIDTH.search(s) and _BAR_BACKGROUND.search(s)))
    if fill is None or fill.get_text(strip=True).replace('\xa0', ''):
        return None
    track = fill.parent
    if getattr(track, 'name', None) != 'div' or not _BAR_BACKGROUND.search(track.get('style', '')):
        return None
    container = track.parent
    spans = [child for child in container.find_all(recursive=False) if child is not track]
    if len(spans) < 2 or any(child.name != 'span' for child in spans):
        return None
    count = spans[-1]
    if not re.fullmatch(r'\s*[\d,.]+\s*', count.get_text()):
        return None
    return (spans[:-1], count, min(100.0, float(_BAR_WIDTH.search(fill['style']).group(1))),
            _bar_color(fill['style'], _BAR_FILL_COLOR), _bar_color(track.get('style'), _BAR_TRACK_COLOR))


def _bar_count(count):
    value = count.get_text().strip().replace(',', '')
    return int(value) if value.isdigit() else None


def _bar_cells(count, max_count, percent):
    """(채움 칸, 전체 칸). 기본은 개수 방식: 값만큼 채우고 최댓값까지 트랙색으로 채운다 (최댓값 2 -> 2:██, 1:█+█).
    개수가 정수가 아니거나 최댓값이 _BAR_MAX_COUNT 를 넘으면 원문 막대 비율(width%)로 10칸을 그린다."""
    if count is not None and max_count is not None and 0 < max_count <= _BAR_MAX_COUNT:
        return count, max_count
    filled = round(percent / 100 * _BAR_CELLS)
    if 0 < percent < 100:  # 0% 가 아니면 최소 1칸, 100% 가 아니면 최대 9칸 (빈 막대·가득 찬 막대로 오해하지 않게)
        filled = min(max(filled, 1), _BAR_CELLS - 1)
    return filled, _BAR_CELLS


def _replace_bar_chart_lists(soup) -> None:
    """모든 항목이 CSS 막대 그래프인 목록을 '이름 | 개수 | █ 막대' 3열 표로 바꾼다.

    원문처럼 머리글·퍼센트 숫자 없이, 막대는 원문 막대색(채움)과 트랙색(빈 부분)의 █ 로 그린다 (칸 수는 _bar_cells)."""
    for listing in list(soup.find_all(['ul', 'ol'])):
        items = listing.find_all('li', recursive=False)
        rows = [_bar_chart_row(item) for item in items]
        if not items or any(row is None for row in rows):
            continue
        counts = [_bar_count(row[1]) for row in rows]
        max_count = None if None in counts else max(counts)
        table = soup.new_tag('table')
        for (labels, count, percent, fill_color, track_color), value in zip(rows, counts):
            tr = soup.new_tag('tr')
            name = soup.new_tag('td')
            for label in labels:
                name.append(label.extract())
            number = soup.new_tag('td')
            number.append(count.extract())
            filled, total = _bar_cells(value, max_count, percent)
            bar = soup.new_tag('td')
            for cells, colour in ((filled, fill_color), (total - filled, track_color)):
                if cells:
                    span = soup.new_tag('span', style=f'color:{colour}')
                    span.string = '█' * cells
                    bar.append(span)
            for cell in (name, number, bar):
                tr.append(cell)
            table.append(tr)
        listing.replace_with(table)


def _replace_wiki_media_tags(soup, nav_string_cls) -> None:
    """Split wiki/markdown image and file references into custom tags outside code blocks."""
    pattern = re.compile(r'!\[[^\]\n]*\]\((?P<markdown_url>https?://[^)\s]+)\)|!(?P<wiki>[^!\n]+)!|\[\^(?P<file>[^\]\n]+)\]')
    for text_node in list(soup.find_all(string=True)):
        if text_node.find_parent(['pre', 'code']):
            continue
        value = str(text_node)
        matches = []
        for match in pattern.finditer(value):
            wiki = match.group('wiki')
            if wiki is not None:
                reference = wiki.partition('|')[0].strip()
                if not (reference.startswith(('https://', 'http://', '/')) or re.search(r'\.[A-Za-z0-9]{1,8}$', reference)):
                    continue  # Punctuation such as 'Hello! How are you!' is not an image.
            matches.append(match)
        if not matches:
            continue
        offset = 0
        for match in matches:
            if match.start() > offset:
                text_node.insert_before(nav_string_cls(value[offset:match.start()]))
            tag = soup.new_tag('migration-file' if match.group('file') is not None else 'migration-image')
            if match.group('wiki') is not None or match.group('markdown_url') is not None:
                reference, _, options = (match.group('wiki') or match.group('markdown_url')).partition('|')
                tag['src'] = reference.strip()
                for key in ('width', 'height'):
                    dimension = re.search(r'(?:^|[,\s])' + key + r'=(\d+)', options)
                    if dimension:
                        tag[key] = dimension[1]
            else:
                tag['src'] = match.group('file')
            text_node.insert_before(tag)
            offset = match.end()
        if offset < len(value):
            text_node.insert_before(nav_string_cls(value[offset:]))
        text_node.extract()


def _parse_table_cell_inline(document):
    """Apply Markdown inline syntax (bold, links, monospace...) to table cells built from raw text.

    convert_pipe_tables slices the paragraph text BEFORE Markdown is parsed, and only the bold header
    row is cleaned up, so `|*Platform*| |` left the literal `**Platform**` in body cells. A cell is
    re-parsed only when it is plain text with markup characters and parses back to ONE paragraph
    (so `1. x` / `- x` cell text is never turned into a list)."""
    def visit(node):
        if node.get('type') in ('tableCell', 'tableHeader'):
            for block in node.get('content', []):
                items = block.get('content') or []
                if block.get('type') == 'paragraph' and items and all(
                        n.get('type') == 'text' and not n.get('marks') for n in items):
                    plain = ''.join(n['text'] for n in items)
                    if re.search(r'[*_`~\[]', plain):
                        parsed = markdown_to_adf(plain)['content']
                        if len(parsed) == 1 and parsed[0].get('type') == 'paragraph' and parsed[0].get('content'):
                            block['content'] = parsed[0]['content']
        for child in node.get('content') or []:
            visit(child)
    visit(document)


def _range_has_code(content, start, end):
    """content(텍스트 노드 목록)의 [start, end) 글자 구간에 code 서식 글자가 있는지."""
    offset = 0
    for item in content:
        length = len(item.get('text', ''))
        if offset < end and offset + length > start and any(m.get('type') == 'code' for m in item.get('marks') or []):
            return True
        offset += length
    return False


def _code_safe_marks(item):
    """ADF 의 code 서식은 link 외 다른 서식과 함께 쓸 수 없다 (INVALID_ADF_STRUCTURE). 나머지는 뺀다."""
    marks = item.get('marks') if isinstance(item, dict) else None
    if marks and any(m.get('type') == 'code' for m in marks) and any(m.get('type') not in ('code', 'link') for m in marks):
        item = dict(item)
        item['marks'] = [m for m in marks if m.get('type') in ('code', 'link')]
    return item


def source_to_adf(content, attachment, warnings=None):
    """attachment(ref, image=bool, width=..., height=...) returns a block node."""
    from bs4 import BeautifulSoup, NavigableString, Comment, Doctype, Declaration, ProcessingInstruction
    warnings = warnings if warnings is not None else []
    if not isinstance(content, str) or not content.strip():
        raise ValueError('Source content is empty')
    content = _normalize_source_html(content)
    content = _XML_DECLARATION.sub('', content)      # Word/Office 붙여넣기의 <?xml ...?> 선언 (글자로 남지 않게)
    soup = BeautifulSoup(content, 'html.parser')
    for tag in list(soup.find_all(['script', 'style', 'head', 'iframe', 'object'])):
        if tag.parent is not None:
            tag.decompose()
    for tag in list(soup.find_all()):
        if tag.attrs is not None and (re.search(r'display\s*:\s*none', tag.get('style', ''), re.I) or 'jeditor-template-watermark' in tag.get('class', [])):
            tag.decompose()
    for node in list(soup.find_all(string=lambda value: isinstance(value, (Comment, Doctype, Declaration, ProcessingInstruction)))):
        node.extract()
    _replace_wiki_media_tags(soup, NavigableString)
    _replace_bar_chart_lists(soup)

    def element_marks(element, marks=None):
        marks = list(marks or [])
        mark_map = {'b': 'strong', 'strong': 'strong', 'i': 'em', 'em': 'em', 'u': 'underline', 's': 'strike', 'del': 'strike', 'code': 'code'}
        if element.name in mark_map:
            marks.append({'type': mark_map[element.name]})
        if element.name == 'a':
            href = html.unescape(element.get('href', '')).strip()
            if safe_url(href):
                marks.append({'type': 'link', 'attrs': {'href': href}})
        if element.name == 'font' and element.get('color') and color(element.get('color')):
            marks.append({'type': 'textColor', 'attrs': {'color': color(element.get('color'))}})
        for declaration in element.get('style', '').split(';'):
            key, _, value = declaration.partition(':')
            if key.strip().lower() == 'color' and color(value):
                marks.append({'type': 'textColor', 'attrs': {'color': color(value)}})
        return marks

    def inline(element, marks=None):
        marks = list(marks or [])
        if isinstance(element, NavigableString):
            value = str(element)
            if not value:
                return []
            node = {'type': 'text', 'text': value}
            if marks:
                node['marks'] = [{'type': 'code'}] if any(m['type'] == 'code' for m in marks) else list({m['type']: m for m in marks}.values())
            return [node]
        if element.name == 'br':
            return [{'type': 'hardBreak'}]
        if _is_attachment_link(element) and element.find(['img', 'migration-image']) is None:
            return inline_attachment_link(element, marks)
        marks = element_marks(element, marks)
        output = []
        for child in element.children:
            output.extend(inline(child, marks))
        return output

    def inline_attachment_link(element, marks):
        """문단/표 칸 안(<span>, <font> 등으로 감싼) DC 첨부 링크.

        블록 위치의 첨부 링크처럼 첨부를 Cloud 로 옮기고, 링크를 Cloud 첨부 주소로 바꾼다.
        보이는 글자(링크 텍스트)와 글자 서식은 그대로 둔다.
        """
        node = attachment(element['href'], image=False)
        pieces = node.get('content', []) if isinstance(node, dict) and node.get('type') == 'paragraph' else None
        if pieces is None:  # 예상 밖 결과: 원래처럼 DC 링크로 둔다
            own = element_marks(element, marks)
            return [item for child in element.children for item in inline(child, own)]
        link = next((mark for piece in pieces for mark in piece.get('marks') or [] if mark.get('type') == 'link'), None)
        own = [mark for mark in element_marks(element, marks) if mark.get('type') != 'link']
        text = [item for child in element.children for item in inline(child, own)]
        visible = any(item.get('type') == 'text' and item['text'].strip() for item in text)
        if link is None:
            # 첨부를 옮기지 못함 (DC 404 등): 링크 글자 뒤에 대체 문구를 붙인다.
            return text + ([{'type': 'text', 'text': ' '}] if visible else []) + [dict(piece) for piece in pieces]
        if not visible:
            return [dict(piece) for piece in pieces]
        for item in text:
            if item.get('type') == 'text':
                item['marks'] = [*(item.get('marks') or []), link]
        return text

    wiki_list = {'next': 1}  # 코드/표/이미지로 끊긴 `#` 목록의 번호를 이어 가기 위한 상태

    def text_blocks(nodes):
        if not nodes:
            return []
        if any(n.get('marks') for n in nodes):
            # `flush()` clears its pending list after this return, so detach the
            # paragraph content before storing it in the output tree.
            return [{'type': 'paragraph', 'content': list(nodes)}]
        # A real newline right before/after `<br/>` (spaces allowed) is HTML whitespace, not a second break.
        parts = []
        for index, n in enumerate(nodes):
            if n['type'] == 'hardBreak':
                parts.append('\n')
                continue
            value = n['text']
            if parts and parts[-1] == '\n' and nodes[index - 1]['type'] == 'hardBreak':
                value = re.sub(r'^[ \t]*\r?\n[ \t]*', '', value)
            if index + 1 < len(nodes) and nodes[index + 1]['type'] == 'hardBreak':
                value = re.sub(r'[ \t]*\r?\n[ \t]*$', '', value)
            parts.append(value)
        text = ''.join(parts)
        # nbsp is layout whitespace in export rows and empty wiki cells.
        text = text.replace('\xa0', ' ')
        text = re.sub(r'(?m)^[\u200b\u200c\ufeff]+', '', text)
        if not text.strip():
            return []
        # Jira templates commonly use a lone dash as an empty-field prompt;
        # CommonMark would otherwise turn it into an empty bullet list item.
        if re.fullmatch(r'\s*-\s*', text):
            return [{'type': 'paragraph', 'content': [{'type': 'text', 'text': '-'}]}]
        # A lone '#' (e.g. a '#' numbering column header) is an empty ATX heading in CommonMark,
        # which would drop the character. Keep it as text.
        if re.fullmatch(r'\s*#{1,6}\s*', text):
            return [{'type': 'paragraph', 'content': [{'type': 'text', 'text': text.strip()}]}]
        markdown = wiki_markdown(text, wiki_list)
        source = {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': markdown}]}]}
        tables, _ = convert_pipe_tables(source, allow_single_column=True)
        _parse_table_cell_inline(tables)
        converted, _, _ = convert_markdown_document(tables)
        output = []
        for block in converted['content']:
            if block['type'] == 'paragraph' and all(item.get('type') == 'text' and not item.get('marks') for item in block.get('content', [])):
                plain = ''.join(item['text'] for item in block['content'])
                output.extend(markdown_to_adf(plain)['content'])
            else:
                output.append(block)
        # 표가 있는 글은 줄 단위로 다시 조립되어 빈 줄이 빈 문단으로 남는다. 빈 줄은 문단 구분일 뿐이므로 버린다
        # (표가 없는 글은 이미 이렇게 처리된다).
        return [block for block in output if not _is_blank_paragraph(block)]

    def _is_attachment_link(el):
        if getattr(el, 'name', None) != 'a':
            return False
        href = el.get('href', '')
        return 'jeditor_file_provider' in href or '/secure/attachment/' in href

    def _emit_media_node(el):
        is_image = el.name != 'migration-file'
        node = attachment(
            el.get('src', ''),
            image=is_image,
            width=el.get('width'),
            height=el.get('height'),
        )
        alt_val = (el.get('alt') or '').strip()
        if is_image and alt_val and isinstance(node, dict) and node.get('type') == 'mediaSingle':
            for child in node.get('content', []):
                if isinstance(child, dict) and child.get('type') == 'media':
                    child.setdefault('attrs', {})
                    child['attrs']['alt'] = alt_val
        return node

    def _clean_heading_inlines(nodes):
        cleaned = []
        for item in nodes:
            if item.get('type') == 'hardBreak':
                # Drop whitespace-only formatting text right before an explicit <br>
                while cleaned and cleaned[-1].get('type') == 'text' and not cleaned[-1]['text'].replace('\xa0', ' ').strip() and '\n' in cleaned[-1]['text']:
                    cleaned.pop()
                cleaned.append({'type': 'hardBreak'})
                continue
            txt = item.get('text', '').replace('\r\n', '\n').replace('\r', '\n')
            if not txt:
                continue
            if not cleaned:
                txt = re.sub(r'^[\n\t ]*(?=\n)', '', txt)
                if not txt.replace('\xa0', ' ').strip() and ('\n' in txt or '\t' in txt):
                    continue
                txt = re.sub(r'^\n[\t ]*', '', txt)
            elif cleaned[-1].get('type') == 'hardBreak':
                txt = re.sub(r'^\n[\t ]*', '', txt)
            if not txt:
                continue
            new_item = deepcopy(item)
            new_item['text'] = txt
            cleaned.append(new_item)
        # Trim leading/trailing formatting whitespace-only nodes and dangling hardBreaks
        while cleaned and (
            cleaned[0].get('type') == 'hardBreak'
            or (cleaned[0].get('type') == 'text' and not cleaned[0]['text'].replace('\xa0', ' ').strip() and ('\n' in cleaned[0]['text'] or '\t' in cleaned[0]['text']))
        ):
            cleaned.pop(0)
        while cleaned and (
            cleaned[-1].get('type') == 'hardBreak'
            or (cleaned[-1].get('type') == 'text' and not cleaned[-1]['text'].replace('\xa0', ' ').strip() and ('\n' in cleaned[-1]['text'] or '\t' in cleaned[-1]['text']))
        ):
            cleaned.pop()
        return cleaned

    def heading_blocks(element, level, outer_marks, *, in_list_item=False):
        h_marks = element_marks(element, outer_marks)
        result_blocks = []
        inline_buf = []
        had_block_content = False
        emitted_text_in_list = False

        def flush_heading_inlines():
            nonlocal emitted_text_in_list
            run = _clean_heading_inlines(inline_buf)
            inline_buf.clear()
            if not run:
                return
            # Check if run has any visible text (or meaningful nbsp)
            if not any(n.get('type') == 'hardBreak' or n.get('text', '').strip() for n in run):
                return
            if in_list_item:
                emitted_text_in_list = True
                result_blocks.append({'type': 'paragraph', 'content': run})
            else:
                result_blocks.append({'type': 'heading', 'attrs': {'level': level}, 'content': run})

        def walk_heading(children, cur_marks):
            nonlocal had_block_content
            for child in children:
                if isinstance(child, NavigableString):
                    inline_buf.extend(inline(child, cur_marks))
                    continue
                cname = child.name
                if cname == 'br':
                    inline_buf.append({'type': 'hardBreak'})
                elif cname in ('img', 'migration-image', 'migration-file'):
                    had_block_content = True
                    flush_heading_inlines()
                    result_blocks.append(_emit_media_node(child))
                elif _is_attachment_link(child) and child.find(['img', 'migration-image']) is None:
                    had_block_content = True
                    flush_heading_inlines()
                    result_blocks.append(attachment(child['href'], image=False))
                elif cname in ('table', 'ul', 'ol', 'pre', 'hr'):
                    had_block_content = True
                    flush_heading_inlines()
                    result_blocks.extend(blocks([child], cur_marks, in_list_item=in_list_item))
                else:
                    walk_heading(child.children, element_marks(child, cur_marks))

        walk_heading(element.children, h_marks)

        if had_block_content:
            flush_heading_inlines()
            warnings.append('Heading with block content converted to separate blocks')
            if in_list_item and emitted_text_in_list:
                warnings.append('Heading inside listItem converted to paragraph')
            return result_blocks

        run = _clean_heading_inlines(inline_buf)
        inline_buf.clear()
        if in_list_item:
            warnings.append('Heading inside listItem converted to paragraph')
            if not run or not any(n.get('type') == 'hardBreak' or n.get('text', '').strip() for n in run):
                return []
            return [{'type': 'paragraph', 'content': run}]
        return [{'type': 'heading', 'attrs': {'level': level}, 'content': run}]

    def pre_blocks(element):
        """<pre> → codeBlock. 안에 이미지/첨부 링크가 있으면 그 자리에서 코드 블록을 나누고 첨부를 넣는다
        (codeBlock 에는 글자만 들어갈 수 있어 그냥 두면 이미지가 사라진다)."""
        language = element.get('data-language')

        def code(text):
            node = {'type': 'codeBlock', 'content': [{'type': 'text', 'text': text}] if text else []}
            if language:
                node['attrs'] = {'language': language}
            return node

        media = [item for item in element.find_all(True)
                 if item.name in ('img', 'migration-image', 'migration-file')
                 or (_is_attachment_link(item) and item.find(['img', 'migration-image']) is None)]
        if not media:
            return [code(element.get_text())]
        media_ids = {id(item) for item in media}
        output, buffer = [], []

        def flush_code():
            text = ''.join(buffer)
            buffer.clear()
            if text.strip():
                output.append(code(text.strip('\r\n')))

        for node in element.descendants:
            if id(node) in media_ids:
                flush_code()
                if node.name in ('img', 'migration-image', 'migration-file'):
                    output.append(_emit_media_node(node))
                else:
                    output.append(attachment(node['href'], image=False))
            elif isinstance(node, NavigableString) and not any(id(parent) in media_ids for parent in node.parents):
                buffer.append(str(node))
        flush_code()
        return output

    def blocks(elements, marks=None, *, in_list_item=False):
        output, pending = [], []
        def flush():
            if pending:
                for blk in text_blocks(pending):
                    if in_list_item and blk.get('type') == 'heading':
                        warnings.append('Heading inside listItem converted to paragraph')
                        output.append({'type': 'paragraph', 'content': blk.get('content', [])})
                    else:
                        output.append(blk)
                pending.clear()
        for element in elements:
            if isinstance(element, NavigableString):
                pending.extend(inline(element, marks))
                continue
            tag = element.name
            contains_block = element.find(['img', 'migration-image', 'migration-file', 'table', 'p', 'div', 'ul', 'ol', 'pre', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'])
            if tag == 'br':
                pending.append({'type': 'hardBreak'})
            elif tag in ('img', 'migration-image', 'migration-file'):
                flush()
                output.append(_emit_media_node(element))
            elif _is_attachment_link(element) and element.find(['img', 'migration-image']) is None:
                flush()
                output.append(attachment(element['href'], image=False))
            elif tag == 'table':
                flush()
                if element.find(['td', 'th']) is None:
                    # Exported templates may end with an empty colgroup-only table.
                    warnings.append('HTML table without cells omitted; any text preserved')
                    output.extend(blocks(list(element.children), marks, in_list_item=in_list_item))
                    continue
                if element.find('table') is not None:
                    # Unwrap layout tables so leaf tables remain editable ADF tables.
                    # Keep outer-cell labels and descriptions in reading order.
                    warnings.append('Outer HTML table unwrapped; innermost tables preserved (outer layout removed)')
                    caption = element.find('caption', recursive=False)
                    if caption is not None:
                        output.extend(blocks(list(caption.children), marks, in_list_item=in_list_item))
                    for row in element.find_all('tr'):
                        if row.find_parent('table') is not element:
                            continue
                        for cell in row.find_all(['td', 'th'], recursive=False):
                            cell_marks = element_marks(cell, marks)
                            # Layout labels such as "1. 사양 현황" are literal text,
                            # not Markdown ordered lists. Join their HTML paragraphs.
                            if (cell.find(['table', 'ul', 'ol', 'pre', 'img', 'migration-image', 'migration-file']) is None
                                    and re.match(r'^\s*\d+\.\s', cell.get_text(' ', strip=True))):
                                label_nodes = []
                                for child in cell.children:
                                    if isinstance(child, NavigableString) and not str(child).strip():
                                        continue
                                    if label_nodes:
                                        label_nodes.append({'type': 'text', 'text': ' '})
                                    label_nodes.extend(inline(child, cell_marks))
                                output.append({'type': 'paragraph', 'content': label_nodes})
                            else:
                                output.extend(blocks(list(cell.children), cell_marks, in_list_item=in_list_item))
                else:
                    output.append(table(element))
            elif tag in ('ul', 'ol'):
                flush()
                items = []
                has_explicit_start = tag == 'ol' and str(element.get('start', '')).isdigit()
                start_order = max(1, int(element['start'])) if has_explicit_start else 1
                batch_start_idx = None
                had_prior_split = False

                def emit_items():
                    nonlocal batch_start_idx, had_prior_split
                    if items:
                        node = {'type': 'bulletList' if tag == 'ul' else 'orderedList', 'content': list(items)}
                        if tag == 'ol' and (has_explicit_start or had_prior_split):
                            node['attrs'] = {'order': start_order + (batch_start_idx or 0)}
                        output.append(node)
                        items.clear()
                        batch_start_idx = None
                        had_prior_split = True

                for li_idx, li in enumerate(element.find_all('li', recursive=False)):
                    segment = []
                    li_lifted_table = False
                    li_consumed_number = False
                    for child in blocks(list(li.children), marks, in_list_item=True):
                        ctype = child.get('type')
                        if ctype == 'table':
                            if segment:
                                if segment[0]['type'] != 'paragraph':
                                    segment.insert(0, {'type': 'paragraph', 'content': []})
                                if batch_start_idx is None:
                                    batch_start_idx = li_idx
                                items.append({'type': 'listItem', 'content': segment})
                                segment = []
                                li_consumed_number = True
                            emit_items()
                            had_prior_split = True
                            li_lifted_table = True
                            output.append(child)
                            warnings.append('HTML list table lifted to document level')
                        elif ctype == 'heading':
                            warnings.append('Heading inside listItem converted to paragraph')
                            segment.append({'type': 'paragraph', 'content': child.get('content', [])})
                        elif ctype == 'blockquote':
                            segment.extend(child.get('content', []))
                        elif ctype == 'rule':
                            segment.append({'type': 'paragraph', 'content': [{'type': 'text', 'text': '---'}]})
                        else:
                            segment.append(child)
                    if segment:
                        if li_lifted_table and li_consumed_number:
                            # Continuation blocks after a lifted table in an already-numbered <li> stay at doc level
                            # so subsequent <li> items preserve their exact original <ol> numbers.
                            output.extend(segment)
                        else:
                            if segment[0]['type'] != 'paragraph':
                                segment.insert(0, {'type': 'paragraph', 'content': []})
                            if batch_start_idx is None:
                                batch_start_idx = li_idx
                            items.append({'type': 'listItem', 'content': segment})
                emit_items()
            elif tag == 'pre':
                flush()
                output.extend(pre_blocks(element))
            elif tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
                flush()
                output.extend(heading_blocks(element, int(tag[1]), marks, in_list_item=in_list_item))
            elif tag in ('b', 'strong', 'i', 'em', 'u', 's', 'del', 'code', 'a', 'span', 'small', 'font'):
                if contains_block:
                    flush()
                    output.extend(blocks(list(element.children), element_marks(element, marks), in_list_item=in_list_item))
                else:
                    pending.extend(inline(element, marks))
            elif tag in ('html', 'body', 'p', 'div', 'section', 'article', 'li', 'blockquote',
                         'tbody', 'thead', 'tfoot', 'tr') or contains_block:
                flush()
                output.extend(blocks(list(element.children), marks, in_list_item=in_list_item))
            elif tag == 'hr':
                flush()
                if in_list_item:
                    output.append({'type': 'paragraph', 'content': [{'type': 'text', 'text': '---'}]})
                else:
                    output.append({'type': 'rule'})
            else:
                pending.extend(inline(element, marks))
        flush()
        return output

    def table(element):
        rows = []
        for row in element.find_all('tr'):
            if row.find_parent('table') is not element:
                continue
            cells = []
            for cell in row.find_all(['td', 'th'], recursive=False):
                content = blocks(list(cell.children))
                node = {'type': 'tableHeader' if cell.name == 'th' else 'tableCell',
                        'content': content or [{'type': 'paragraph', 'content': []}]}
                attrs = {}
                for key in ('colspan', 'rowspan'):
                    value = str(cell.get(key, ''))
                    if value.isdigit() and int(value) > 0:
                        attrs[key] = int(value)
                for declaration in cell.get('style', '').split(';'):
                    key, _, value = declaration.partition(':')
                    if key.strip().lower() == 'background-color' and color(value):
                        attrs['background'] = color(value)
                if attrs:
                    node['attrs'] = attrs
                cells.append(node)
            if cells:
                rows.append({'type': 'tableRow', 'content': cells})
        if not rows:
            raise ValueError('Source HTML table has no cells')
        return {'type': 'table', 'content': rows}

    try:
        document = {'type': 'doc', 'version': 1, 'content': blocks(list(soup.children))}
    finally:
        soup.decompose()
    def wiki_colors(nodes):
        output, active_color = [], None
        for node in nodes:
            if node.get('type') != 'text' or any(m['type'] == 'code' for m in node.get('marks', [])):
                output.append(node)
                continue
            def emit(text):
                if text:
                    part = deepcopy(node)
                    part['text'] = text
                    if active_color:
                        part['marks'] = [m for m in part.get('marks', []) if m['type'] != 'textColor'] + [
                            {'type': 'textColor', 'attrs': {'color': active_color}}]
                    output.append(part)
            cursor = 0
            for match in re.finditer(r'\{color(?::([^}\n]+))?\}', node['text']):
                emit(node['text'][cursor:match.start()])
                selected = color(match[1]) if match[1] else None
                if match[1] and selected:
                    active_color = selected
                elif not match[1] and active_color:
                    active_color = None
                else:
                    emit(match[0])
                cursor = match.end()
            emit(node['text'][cursor:])
        return output

    def normalize(node):
        if node.get('type') in ('paragraph', 'heading'):
            node['content'] = wiki_colors(node.get('content', []))
            # Jira wiki +underline+ may wrap text that already has a strong mark.
            content = node.get('content', [])
            if content and all(item.get('type') == 'text' for item in content):
                text = ''.join(item['text'] for item in content)
                matches = list(re.finditer(r'(?<![\w+])\+(?=\S)([^\n]+?)(?<=\S)\+(?![\w+])', text))
                # 코드 서식(<code>)에 걸친 +...+ 는 밑줄 표기가 아니다: "(+<code>A</code>), <code>B</code>(+"
                matches = [match for match in matches
                           if not _range_has_code(content, match.start(), match.end())]
                if matches:
                    marked, offset = [], 0
                    for match in matches:
                        marked.extend(_slice(content, offset, match.start()))
                        inner = _slice(content, match.start() + 1, match.end() - 1)
                        for item in inner:
                            item['marks'] = [m for m in item.get('marks', []) if m['type'] != 'underline'] + [{'type': 'underline'}]
                        marked.extend(inner)
                        offset = match.end()
                    marked.extend(_slice(content, offset, len(text)))
                    node['content'] = marked
            fixed = []
            items = node.get('content', [])
            for position, item in enumerate(items):
                if item.get('type') == 'text':
                    txt_val = item['text'].replace('\r\n', '\n').replace('\r', '\n').replace('\u2028', '\n').replace(_LIST_DOT, '.')
                    if fixed and fixed[-1].get('type') == 'hardBreak':
                        txt_val = re.sub(r'^[\t ]*\n[\t ]*', '', txt_val)
                    if position + 1 < len(items) and items[position + 1].get('type') == 'hardBreak':
                        txt_val = re.sub(r'[\t ]*\n[\t ]*$', '', txt_val)  # newline just before `<br/>` is whitespace
                    if not txt_val:
                        continue
                    if '\n' in txt_val:
                        for index, part in enumerate(txt_val.split('\n')):
                            if index:
                                fixed.append({'type': 'hardBreak'})
                            if part:
                                segment = deepcopy(item)
                                segment['text'] = part
                                fixed.append(segment)
                    else:
                        segment = deepcopy(item)
                        segment['text'] = txt_val
                        fixed.append(segment)
                else:
                    fixed.append(item)
            node['content'] = [_code_safe_marks(item) for item in fixed]
        for child in node.get('content', []):
            normalize(child)
    normalize(document)
    repair_adf(document, warnings)
    if not document['content']:

        document['content'] = [{'type': 'paragraph', 'content': []}]
    return document


_ADF_CONTAINERS_NEEDING_CONTENT = ('tableCell', 'tableHeader', 'listItem')


def _repair_table(table, warnings):
    """Make a table rectangular, as ADF requires. Ragged HTML/wiki tables render in a browser, not in Jira Cloud.

    Rowspans past the last row are cut; spans that collide are reduced; short rows are padded.
    A short row with a single cell (typical title row) spans the full width instead of being padded.
    """
    rows = [row for row in table.get('content', []) if row.get('type') == 'tableRow' and row.get('content')]
    if len(rows) != len(table.get('content', [])):
        table['content'] = rows
    if not rows:
        return
    total, occupied, changed = len(rows), set(), False
    placed = []  # (row index, cell, column)
    for r_idx, row in enumerate(rows):
        col = 0
        for cell in row['content']:
            attrs = cell.get('attrs') if isinstance(cell.get('attrs'), dict) else {}
            rs, cs = attrs.get('rowspan', 1), attrs.get('colspan', 1)
            rs = rs if isinstance(rs, int) and not isinstance(rs, bool) and rs > 0 else 1
            cs = cs if isinstance(cs, int) and not isinstance(cs, bool) and cs > 0 else 1
            while (r_idx, col) in occupied:
                col += 1
            if r_idx + rs > total:
                rs = total - r_idx
            while rs > 1 and any((r_idx + dr, col + dc) in occupied for dr in range(rs) for dc in range(cs)):
                rs -= 1
            while cs > 1 and any((r_idx, col + dc) in occupied for dc in range(cs)):
                cs -= 1
            if (rs, cs) != (attrs.get('rowspan', 1), attrs.get('colspan', 1)):
                changed = True
            for key, value in (('rowspan', rs), ('colspan', cs)):
                if value > 1:
                    attrs[key] = value
                else:
                    attrs.pop(key, None)
            if attrs:
                cell['attrs'] = attrs
            else:
                cell.pop('attrs', None)
            for dr in range(rs):
                for dc in range(cs):
                    occupied.add((r_idx + dr, col + dc))
            placed.append((r_idx, cell, col))
            col += cs
    width = max(c for _, c in occupied) + 1
    for r_idx, row in enumerate(rows):
        used = sum(1 for r, _ in occupied if r == r_idx)
        if used == width:
            continue
        changed = True
        own = [(cell, col) for r, cell, col in placed if r == r_idx]
        spanned_from_above = used - sum((cell.get('attrs') or {}).get('colspan', 1) for cell, _ in own)
        if (len(own) == 1 and spanned_from_above == 0 and own[0][1] == 0
                and (own[0][0].get('attrs') or {}).get('rowspan', 1) == 1):
            # Single-cell title row: span the full width instead of adding empty cells.
            own[0][0].setdefault('attrs', {})['colspan'] = width
            for dc in range(width):
                occupied.add((r_idx, dc))
            continue
        kind = row['content'][-1].get('type', 'tableCell')
        col = 0
        for _ in range(width - used):
            while (r_idx, col) in occupied:
                col += 1
            row['content'].append({'type': kind, 'content': [{'type': 'paragraph', 'content': []}]})
            occupied.add((r_idx, col))
    if changed:
        message = 'Ragged table normalized to a rectangular grid (spans adjusted or empty cells added)'
        if message not in warnings:
            warnings.append(message)


def repair_adf(document, warnings=None):
    """Last structural pass before validation: fixes shapes ADF rejects but HTML/wiki sources allow.

    - listItem must start with a paragraph
    - empty blockquotes are dropped
    - tableCell/tableHeader/listItem must not be empty
    - tables must be rectangular
    - listItem/blockquote 안의 heading → paragraph, 안의 blockquote → 풀어서 내용만 둔다
      (위키 `* # 제목`, `>> 인용`, `- > 인용` 등. ADF 는 이 중첩을 허용하지 않는다)
    """
    warnings = warnings if warnings is not None else []

    def visit(node):
        content = node.get('content')
        if not isinstance(content, list):
            return
        parent_type = node.get('type')
        kept = []
        for child in content:
            if not isinstance(child, dict):
                kept.append(child)
                continue
            visit(child)
            ctype = child.get('type')
            if ctype == 'blockquote' and not child.get('content'):
                continue
            if parent_type in ('listItem', 'blockquote'):
                if ctype == 'heading':
                    warnings.append(f'Heading inside {parent_type} converted to paragraph')
                    child = {'type': 'paragraph', 'content': child.get('content', [])}
                elif ctype == 'blockquote':
                    warnings.append(f'Blockquote inside {parent_type} unwrapped (ADF does not allow this nesting)')
                    kept.extend(child.get('content', []))
                    continue
            kept.append(child)
        node['content'] = kept
        ntype = node.get('type')
        if ntype in _ADF_CONTAINERS_NEEDING_CONTENT and not kept:
            node['content'] = [{'type': 'paragraph', 'content': []}]
        elif ntype == 'listItem' and kept[0].get('type') != 'paragraph':
            kept.insert(0, {'type': 'paragraph', 'content': []})
        elif ntype == 'table':
            _repair_table(node, warnings)

    visit(document)
    return document
