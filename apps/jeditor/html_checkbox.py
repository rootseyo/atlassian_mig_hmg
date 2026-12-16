"""Preserve HTML checkbox state as portable text before sanitizing or converting HTML."""
from html.parser import HTMLParser
import re


class _CheckboxSymbols(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts = []

    def _start(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'input' and str(attributes.get('type') or '').strip().lower() == 'checkbox':
            if 'hidden' in attributes or re.search(r'(?:^|;)\s*display\s*:\s*none\b', attributes.get('style') or '', re.I):
                return
            self.parts.append('• ')
        else:
            self.parts.append(self.get_starttag_text())

    handle_starttag = _start
    handle_startendtag = _start

    def handle_endtag(self, tag):
        if tag != 'input':
            self.parts.append(f'</{tag}>')

    def handle_data(self, data):
        self.parts.append(data)

    def handle_entityref(self, name):
        self.parts.append('&' + name + ';')

    def handle_charref(self, name):
        self.parts.append('&#' + name + ';')

    def handle_comment(self, data):
        self.parts.append('<!--' + data + '-->')

    def handle_decl(self, decl):
        self.parts.append('<!' + decl + '>')

    def handle_pi(self, data):
        self.parts.append('<?' + data + '>')


def checkbox_inputs_to_symbols(source: str) -> str:
    if not source or not re.search(r'<input\b', source, re.I):
        return source
    parser = _CheckboxSymbols()
    parser.feed(source)
    parser.close()
    return ''.join(parser.parts)
