#!/usr/bin/env python3
"""Render a report as one self-contained HTML file.

    render.py <report.json> <out.html>     validate, then write the report
    render.py --check <report.json>        validate only

A report is what the user asked to read: findings, where work stands, an explanation. It opens with the answer and
goes on section by section, each made of blocks: text, an example, today beside after, a list of findings, a table,
a note, a board of cards. It ends with what it rests on and what was not checked. A report that is only its headings does not render:
exit status 2 lists every gap.

The page's stylesheet and script are page.css and page.js beside this file, after reportkit's base.css.
"""
import hashlib
import html
import json
import os
import re
import sys

# The files beside this one, wherever a link to it was run from.
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import reportkit
from reportkit import checks
from reportkit.parts import evidence_list, example_html
from reportkit.text import bullets, inline, plain, prose, text_of

# The least a summary can hold and still be the answer. Below it the report opens with a label.
MIN_SUMMARY = 120
NOTES = ('note', 'warning')
# Ids the page gives its own parts. A section with one of them would be found in its place.
PAGE_IDS = frozenset(('nav', 'navbtn', 'scrim', 'stale', 'reload', 'limits', 'report-data'))
# Below this many sections the page drops the list beside the text.
NAV_FROM = 3
LIMITS = 'Evidence and limits'
# A board's field is part of an attribute's name in the page.
FIELD = re.compile(r'[a-z][a-z0-9-]*')
# The group of cards that have no value for the field the board is grouped by.
NO_VALUE = 'None'


def side_gaps(where, name, side, out):
    if not isinstance(side, dict) or not (text_of(side.get('text')) or text_of(side.get('code'))):
        out.append(f'{where}: `{name}` needs a `text` or `code` that shows it')


def text_gaps(where, block, out):
    if not text_of(block.get('text')):
        out.append(f'{where}: `text` is required')


def compare_gaps(where, block, out):
    for name in ('before', 'after'):
        side_gaps(where, name, block.get(name), out)


def items_gaps(where, block, out):
    items = block.get('items')
    if not isinstance(items, list) or not items:
        out.append(f'{where}: `items` lists at least one item, each with a `lead` and a `text`')
        return
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict) or not text_of(item.get('lead')) or not text_of(item.get('text')):
            out.append(f'{where} item {number}: an item needs a `lead`, the finding or action, and a `text` that backs it')


def table_gaps(where, block, out):
    columns, rows = block.get('columns'), block.get('rows')
    if not isinstance(columns, list) or not columns or not all(text_of(c) for c in columns):
        out.append(f'{where}: `columns` names at least one column')
        return
    if not isinstance(rows, list) or not rows:
        out.append(f'{where}: `rows` lists at least one row')
        return
    for number, row in enumerate(rows, 1):
        if not isinstance(row, list) or len(row) != len(columns) or not all(isinstance(cell, str) for cell in row):
            out.append(f'{where} row {number}: a row is one text for each of the {len(columns)} columns')


def note_gaps(where, block, out):
    text_gaps(where, block, out)
    if block.get('kind', 'note') not in NOTES:
        out.append(f'{where}: `kind` is one of {", ".join(NOTES)}')


def board_gaps(where, block, out):
    fields = block.get('fields')
    if (not isinstance(fields, dict) or not fields
            or not all(isinstance(name, str) and FIELD.fullmatch(name) for name in fields)
            or not all(isinstance(values, list) and all(isinstance(v, str) for v in values) for values in fields.values())):
        out.append(f'{where}: `fields` maps each field a card can be grouped by to its values in order, '
                   'such as {"status": ["ready", "blocked"]}; a field\'s name is lower-case letters, digits and "-"')
        return
    if block.get('group_by') not in fields:
        out.append(f'{where}: `group_by` names one of the fields {sorted(fields)}')
    cards = block.get('cards')
    if not isinstance(cards, list) or not cards:
        out.append(f'{where}: `cards` lists at least one card, each with a `title`')
        return
    for number, card in enumerate(cards, 1):
        here = f'{where} card {number}'
        if not isinstance(card, dict) or not text_of(card.get('title')):
            out.append(f'{here}: a card needs a `title`')
            continue
        held = card.get('fields', {})
        if not isinstance(held, dict) or not all(name in fields and isinstance(value, str) for name, value in held.items()):
            out.append(f'{here}: `fields` gives a text value for fields the board names {sorted(fields)}')
        url = card.get('url')
        if url is not None and not (isinstance(url, str) and re.fullmatch(r'https?://\S+', url)):
            out.append(f'{here}: `url` is an http or https address')


def example_block_gaps(where, block, out):
    checks.example_gaps(where, block, out)


def side_html(side, label):
    return example_html({'label': text_of(side.get('label')) or label, 'text': side.get('text'), 'code': side.get('code')})


def text_html(block):
    return prose(block['text'])


def compare_html(block):
    label = f'<h4>{inline(block["label"])}</h4>' if text_of(block.get('label')) else ''
    return (f'<div class="compare">{label}<div class="sides">{side_html(block["before"], "Today")}'
            f'{side_html(block["after"], "After")}</div></div>')


def list_html(block):
    tag = 'ol' if block.get('ordered') is True else 'ul'
    items = []
    for item in block['items']:
        mark = f' <span class="mark">{inline(item["mark"])}</span>' if text_of(item.get('mark')) else ''
        items.append(f'<li><p class="lead"><strong>{inline(item["lead"])}</strong>{mark}</p>{prose(item["text"])}</li>')
    return f'<{tag} class="items">{"".join(items)}</{tag}>'


def table_html(block):
    caption = f'<figcaption>{inline(block["caption"])}</figcaption>' if text_of(block.get('caption')) else ''
    head = ''.join(f'<th scope="col">{inline(c)}</th>' for c in block['columns'])
    body = ''.join('<tr>' + ''.join(f'<td>{inline(cell)}</td>' for cell in row) + '</tr>' for row in block['rows'])
    return (f'<figure class="table">{caption}<div class="scroll"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{body}</tbody></table></div></figure>')


def note_html(block):
    title = f'<p class="lead"><strong>{inline(block["title"])}</strong></p>' if text_of(block.get('title')) else ''
    return f'<aside class="note {block.get("kind", "note")}">{title}{prose(block["text"])}</aside>'


def grouped(cards, field, order):
    """The cards' numbers by their value for a field: the values in the field's order, then any others, then none."""
    found = {}
    for number, card in enumerate(cards):
        found.setdefault(text_of(card.get('fields', {}).get(field)), []).append(number)
    values = [v for v in order if v in found] + sorted(v for v in found if v and v not in order)
    if '' in found:
        values.append('')
    return [(value, found[value]) for value in values]


def card_html(card, fields, number):
    held = card.get('fields', {})
    data = ''.join(f' data-f-{name}="{html.escape(text_of(held.get(name)), quote=True)}"' for name in fields)
    ref = text_of(card.get('ref'))
    if ref and card.get('url'):
        ref = f'<a href="{html.escape(card["url"], quote=True)}" target="_blank" rel="noopener noreferrer">{plain(ref)}</a> '
    elif ref:
        ref = f'{plain(ref)} '
    # A chip names its field: "medium" alone could be an impact or a difficulty.
    chips = ''.join(f'<span class="mark" data-chip="{name}"><span class="of">{name}</span> {plain(held[name])}</span>'
                    for name in fields if text_of(held.get(name)))
    text = prose(card['text']) if text_of(card.get('text')) else ''
    return (f'<article class="bcard" data-n="{number}"{data}><p class="lead">{ref}<strong>{inline(card["title"])}</strong></p>'
            f'<p class="chips">{chips}</p>{text}</article>')


def board_html(block):
    """Cards in groups, one for each value of a field. The page's script regroups and filters them in place."""
    fields, first = block['fields'], block['group_by']
    cards = [card_html(card, fields, number) for number, card in enumerate(block['cards'])]
    columns = []
    for value, mine in grouped(block['cards'], first, fields[first]):
        inside = ''.join(cards[number] for number in mine)
        columns.append(f'<section class="col" data-value="{html.escape(value, quote=True)}"><h3>{plain(value) or NO_VALUE}'
                       f' <span class="n">{len(mine)}</span></h3><div class="cards">{inside}</div></section>')
    groups = ''.join(f'<option value="{name}"{" selected" if name == first else ""}>{name.capitalize()}</option>' for name in fields)
    filters = ''
    for name, order in fields.items():
        seen = [value for value, _ in grouped(block['cards'], name, order) if value]
        options = ''.join(f'<option value="{html.escape(v, quote=True)}">{plain(v)}</option>' for v in seen)
        filters += (f'<label>{name.capitalize()} <select class="bfilter" data-field="{name}"><option value="">All</option>'
                    f'{options}</select></label>')
    order = html.escape(json.dumps(fields), quote=True)
    return (f'<div class="board" data-group="{first}" data-fields="{order}">'
            f'<div class="boardbar"><label>Group by <select class="bgroup">{groups}</select></label>{filters}'
            '<input type="search" class="bsearch" placeholder="Search" aria-label="Search the cards">'
            '<span class="bcount" role="status"></span></div>'
            f'<div class="cols">{"".join(columns)}</div></div>')


# Each kind of block: what is wrong with one, and its HTML.
BLOCKS = {
    'text': (text_gaps, text_html),
    'example': (example_block_gaps, example_html),
    'compare': (compare_gaps, compare_html),
    'list': (items_gaps, list_html),
    'table': (table_gaps, table_html),
    'note': (note_gaps, note_html),
    'board': (board_gaps, board_html),
}


def section_gaps(section, out):
    if not isinstance(section, dict):
        out.append('a section is an object')
        return
    where = f'section {text_of(section.get("id")) or "?"}'
    checks.id_gaps(where, 'id', section.get('id'), PAGE_IDS, (), out)
    if not text_of(section.get('title')):
        out.append(f'{where}: `title` is required')
    blocks = section.get('blocks')
    if not isinstance(blocks, list) or not blocks:
        out.append(f'{where}: `blocks` holds at least one block; a section with none is a heading')
        return
    for number, block in enumerate(blocks, 1):
        here = f'{where} block {number}'
        kind = block.get('type') if isinstance(block, dict) else None
        if kind not in BLOCKS:
            out.append(f'{here}: `type` is one of {", ".join(BLOCKS)}')
            continue
        BLOCKS[kind][0](here, block, out)


def gaps(report):
    """Every reason the report cannot be read from; empty when it can."""
    out = []
    if not isinstance(report, dict):
        return ['the report is a JSON object']
    if not text_of(report.get('title')):
        out.append('`title` is required')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text_of(report.get('date'))):
        out.append('`date` is the day the facts were read, as YYYY-MM-DD')
    checks.short('report', 'summary', report.get('summary'), MIN_SUMMARY, out)
    sections = report.get('sections')
    if not isinstance(sections, list) or not sections:
        out.append('`sections` lists at least one section')
        return out
    for section in sections:
        section_gaps(section, out)
    ids = [text_of(s.get('id')) for s in sections if isinstance(s, dict)]
    if len(set(ids)) != len(ids):
        out.append('section ids repeat')
    checks.evidence_gaps('report', report.get('evidence', []), out)
    checks.list_gaps('report', 'not_checked', report.get('not_checked'), out)
    return out


def section_html(section):
    ident = html.escape(section['id'], quote=True)
    intro = f'<p class="secintro">{inline(section["intro"])}</p>' if text_of(section.get('intro')) else ''
    blocks = ''.join(BLOCKS[block['type']][1](block) for block in section['blocks'])
    return f'<section class="sec" id="{ident}"><h2>{inline(section["title"])}</h2>{intro}{blocks}</section>'


def limits_html(report):
    """What the report rests on and what was not checked, in the open: a reader acts on it. Empty when neither."""
    rows = report.get('evidence') or []
    unchecked = bullets(report.get('not_checked'))
    if not rows and not unchecked:
        return ''
    rests = f'<h3>What this rests on</h3>{evidence_list(rows)}' if rows else ''
    left = f'<h3>Not checked</h3>{unchecked}' if unchecked else ''
    return f'<section class="sec" id="limits"><h2>{LIMITS}</h2>{rests}{left}</section>'


def nav_html(report, limits):
    links = [(section['id'], section['title']) for section in report['sections']]
    if limits:
        links.append(('limits', LIMITS))
    items = ''.join(f'<li><a href="#{html.escape(ident, quote=True)}">{plain(title)}</a></li>' for ident, title in links)
    return f'<nav class="side" id="nav" aria-label="Sections"><ol>{items}</ol></nav>'


def page_part(name):
    with open(os.path.join(HERE, name), encoding='utf-8') as handle:
        return handle.read()


def build(report):
    """Names this rendering: a page that is open asks the server for it to learn that the report was corrected."""
    digest = hashlib.sha256()
    for part in (json.dumps(report, sort_keys=True), reportkit.stylesheet(), page_part('page.css'), page_part('page.js')):
        digest.update(part.encode())
    return digest.hexdigest()[:12]


def render(report):
    limits = limits_html(report)
    sections = ''.join(section_html(section) for section in report['sections'])
    project = f' · {inline(report["project"])}' if text_of(report.get('project')) else ''
    boards = any(block['type'] == 'board' for section in report['sections'] for block in section['blocks'])
    # A board's groups sit side by side, so its page is not held to the width text reads well at.
    looks = ' '.join(name for name, on in (('nonav', len(report['sections']) < NAV_FROM), ('wide', boards)) if on)
    style, script = reportkit.stylesheet() + page_part('page.css'), page_part('page.js')
    # What the page's script needs, and nothing more. "</" is escaped so no string can close the element early.
    data = json.dumps({'build': build(report)}).replace('</', '<\\/')
    return f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{html.escape(report['title'])}</title><style>{style}</style></head><body class="{looks}">
<header class="top">
<button type="button" id="navbtn" aria-expanded="false" aria-controls="nav" aria-label="The list of sections">&#9776;<span class="lbl"> Sections</span></button>
<span class="name">{inline(report['title'])}</span>
<div id="stale" role="status"><span>This report was updated after you opened it.</span><button type="button" id="reload">Reload</button></div>
</header>
<div class="layout">
{nav_html(report, limits)}
<div class="scrim" id="scrim"></div>
<main>
<div class="intro"><h1>{inline(report['title'])}</h1>
<p class="meta">Facts read {inline(report['date'])}{project}</p>
{prose(report['summary'])}</div>
{sections}{limits}
</main></div>
<script type="application/json" id="report-data">{data}</script><script>{script}</script></body></html>
'''


def main(argv):
    check_only = len(argv) == 3 and argv[1] == '--check'
    if not check_only and len(argv) != 3:
        sys.stderr.write(__doc__)
        return 64
    source = argv[2] if check_only else argv[1]
    with open(source, encoding='utf-8') as handle:
        report = json.load(handle)
    missing = gaps(report)
    if missing:
        checks.write_gaps(source, missing, 'the report is not complete as written')
        return 2
    if check_only:
        return 0
    with open(argv[2], 'w', encoding='utf-8') as handle:
        handle.write(render(report))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
