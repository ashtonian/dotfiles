"""The text a report's source may hold, and its HTML.

A field takes `code`, **bold**, *emphasis* and [text](https://…) links. A blank line starts a paragraph, and a block
of lines that each start with "- " is a list. Everything else is shown as written.
"""
import html
import re

EMPHASIS = r'(?<![\w*])\*([^\s*](?:[^*]*[^\s*])?)\*(?![\w*])'


def text_of(value):
    return value.strip() if isinstance(value, str) else ''


def inline(value):
    """Escape, then allow `code`, **bold**, *emphasis* and [text](https://…) links, which open beside the report."""
    codes = []

    def held(match):
        codes.append(match.group(1))
        return f'\x00{len(codes) - 1}\x00'

    # Code is set aside first and put back last: an asterisk in it is an asterisk, and bold may run across it.
    text = re.sub(r'`([^`]+)`', held, html.escape(text_of(value).replace('\x00', ''), quote=True))
    text = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(EMPHASIS, r'<em>\1</em>', text)
    text = re.sub(r'\[([^\]]+)\]\((https?://[^\s)]+)\)',
                  r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>', text)
    return re.sub(r'\x00(\d+)\x00', lambda match: f'<code>{codes[int(match.group(1))]}</code>', text)


def bare(value):
    """The text without its markup: for a page's script, and for what is written to a file."""
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text_of(value)).replace('`', '').replace('**', '')
    return re.sub(EMPHASIS, r'\1', text)


def plain(value):
    """The text without its markup, escaped: for a list of links, where markup would only be noise."""
    return html.escape(bare(value), quote=True)


def prose(value):
    """Blank lines separate paragraphs; a block of "- " lines is a list."""
    blocks = []
    for block in re.split(r'\n\s*\n', text_of(value)):
        lines = [line for line in block.split('\n') if line.strip()]
        if not lines:
            continue
        if all(line.lstrip().startswith('- ') for line in lines):
            items = ''.join(f'<li>{inline(line.lstrip()[2:])}</li>' for line in lines)
            blocks.append(f'<ul>{items}</ul>')
        else:
            blocks.append(f'<p>{inline(" ".join(line.strip() for line in lines))}</p>')
    return ''.join(blocks)


def bullets(items):
    kept = [i for i in items or [] if text_of(i)]
    if not kept:
        return ''
    return '<ul>' + ''.join(f'<li>{inline(i)}</li>' for i in kept) + '</ul>'
