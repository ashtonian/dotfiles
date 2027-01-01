#!/usr/bin/env python3
"""Render a decision brief as one self-contained HTML file.

    render.py <brief.json> <out.html>     validate, then write the report
    render.py --check <brief.json>        validate only

A decision that lacks its context does not render: the checks below are the
skill's rule that a reader who has not seen the project in a month can decide
from the report alone. Exit status 2 lists every gap; fix the content, never
pad it.

The reader answers in the report. Every decision is open until it is answered;
a click on an option answers it and collapses it to its title, a click on a
title opens or collapses it, and a list beside the text shows where the reader
is. The recommended option is preselected and is not an answer until the
reader clicks it or confirms it. serve.py keeps the answers as they are given;
a copy opened from disk has nowhere to send, so it keeps them in the browser
and offers them as text.

The page's stylesheet and script are page.css and page.js beside this file.
"""
import hashlib
import html
import json
import os
import re
import sys

# The files beside this one, wherever a link to it was run from.
HERE = os.path.dirname(os.path.realpath(__file__))

# The least a field can hold and still explain something. Below these a
# decision is a label, which is the failure this renderer exists to refuse.
MIN_CHARS = {'intro': 80, 'what_it_is': 150, 'today': 100, 'problem': 100, 'why_yours': 40, 'if_nothing': 40,
             'option.what': 80, 'option.after': 60, 'recommendation.why': 100}
BLOCKING = ('high', 'medium', 'low')
EVIDENCE = ('verified', 'reported', 'inferred')
# An id is a link target and a key in the answers, so it holds nothing a URL would need escaped.
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
TAG = re.compile(r'[a-z0-9][a-z0-9-]*')
# Ids the page gives its own parts. A decision with one of them would be found in its place.
PAGE_IDS = frozenset(('nav', 'navbtn', 'scrim', 'pbar', 'ptext', 'filter', 'q', 'expandall', 'collapseall', 'keysbtn',
                      'review', 'stale', 'reload', 'empty', 'endnote', 'prev', 'nextc', 'dTitle', 'dSub', 'save', 'nextopen',
                      'cnext', 'dlg', 'dlgtitle', 'count', 'summary', 'rest', 'send', 'status', 'fallback', 'as-text',
                      'copy', 'close', 'keysdlg', 'keystitle', 'keysclose', 'brief-data'))
PAGE_PREFIXES = ('sec-', 'bg-', 'note')
# A brief with no sections is shown as one, under this heading.
ONE_SECTION = {'id': 'all', 'title': 'The decisions'}
# Below these counts the page drops what only a long brief needs: the list beside the text (which a brief with
# sections always has), then filter and search.
NAV_FROM = 4
FILTER_FROM = 8
INDEX_OPEN_UP_TO = 12


def text_of(value):
    return value.strip() if isinstance(value, str) else ''


def short(where, name, value, floor, out):
    size = len(text_of(value))
    if size < floor:
        out.append(f'{where}: `{name}` has {size} characters; it needs at least {floor} to explain itself')


def list_gaps(where, name, value, out):
    """A field that is shown as a list is a list of text, when it is given at all."""
    if value is not None and not (isinstance(value, list) and all(isinstance(item, str) for item in value)):
        out.append(f'{where}: `{name}` is a list of text')


def example_gaps(where, example, out):
    if not isinstance(example, dict) or not text_of(example.get('label')):
        out.append(f'{where}: `example` needs a `label` and a `text` or `code`')
        return
    if not text_of(example.get('text')) and not text_of(example.get('code')):
        out.append(f'{where}: `example` needs a `text` or `code` that shows the case')


def option_gaps(where, option, out):
    if not isinstance(option, dict):
        out.append(f'{where}: an option is an object')
        return
    for name in ('key', 'name'):
        if not text_of(option.get(name)):
            out.append(f'{where}: an option needs `{name}`')
    here = f'{where} option {text_of(option.get("key")) or "?"}'
    short(here, 'what', option.get('what'), MIN_CHARS['option.what'], out)
    short(here, 'after', option.get('after'), MIN_CHARS['option.after'], out)
    for name in ('benefits', 'drawbacks'):
        items = option.get(name)
        if not isinstance(items, list) or not [i for i in items if text_of(i)]:
            out.append(f'{here}: `{name}` needs at least one entry; an option with none is not an option')
    if 'example' in option:
        example_gaps(here, option['example'], out)


def id_gaps(where, name, value, out):
    found = text_of(value)
    if not found:
        out.append(f'{where}: `{name}` is required')
    elif not ID.fullmatch(found):
        out.append(f'{where}: `{name}` is letters, digits, ".", "_" and "-", starting with a letter or digit')
    elif found in PAGE_IDS or found.startswith(PAGE_PREFIXES):
        out.append(f'{where}: `{name}` {found!r} is a name the page uses for one of its own parts; choose another')


def decision_gaps(decision, sections, out):
    if not isinstance(decision, dict):
        out.append('a decision is an object')
        return
    where = f'decision {text_of(decision.get("id")) or "?"}'
    id_gaps(where, 'id', decision.get('id'), out)
    if not text_of(decision.get('title')):
        out.append(f'{where}: `title` is required')
    if sections is not None and text_of(decision.get('section')) not in sections:
        out.append(f'{where}: `section` names one of the brief\'s sections {sorted(sections)}')
    question = text_of(decision.get('question'))
    if not question.endswith('?'):
        out.append(f'{where}: `question` states the decision as one question ending in "?"')
    for name in ('what_it_is', 'today', 'problem', 'why_yours', 'if_nothing'):
        short(where, name, decision.get(name), MIN_CHARS[name], out)
    example_gaps(where, decision.get('example'), out)
    for name in ('blocks', 'not_checked'):
        list_gaps(where, name, decision.get(name), out)
    blocking = decision.get('blocking', 'medium')
    if blocking not in BLOCKING:
        out.append(f'{where}: `blocking` is one of {", ".join(BLOCKING)}')
    tags = decision.get('tags', [])
    if not isinstance(tags, list) or not all(isinstance(t, str) and TAG.fullmatch(t) for t in tags):
        out.append(f'{where}: `tags` is a list of short lower-case words, such as "user-visible"')
    options = decision.get('options')
    if not isinstance(options, list) or len(options) < 2:
        out.append(f'{where}: a decision has at least two options; with one there is nothing to decide')
        options = options if isinstance(options, list) else []
    for option in options:
        option_gaps(where, option, out)
    keys = [text_of(o.get('key')) for o in options if isinstance(o, dict)]
    if len(set(keys)) != len(keys):
        out.append(f'{where}: option keys repeat')
    recommendation = decision.get('recommendation')
    if not isinstance(recommendation, dict):
        out.append(f'{where}: `recommendation` is required, with `option` and `why`')
    else:
        if text_of(recommendation.get('option')) not in keys:
            out.append(f'{where}: `recommendation.option` names one of the option keys {keys}')
        short(where, 'recommendation.why', recommendation.get('why'), MIN_CHARS['recommendation.why'], out)
        for name in ('assumptions', 'would_change_if'):
            list_gaps(where, f'recommendation.{name}', recommendation.get(name), out)
    after = decision.get('after_answer')
    if not isinstance(after, list) or not [a for a in after if text_of(a)]:
        out.append(f'{where}: `after_answer` lists what happens once it is answered')
    evidence = decision.get('evidence', [])
    if not isinstance(evidence, list):
        out.append(f'{where}: `evidence` is a list of entries, each with `claim`, `source` and `status`')
        evidence = []
    for item in evidence:
        if not isinstance(item, dict) or not text_of(item.get('claim')) or not text_of(item.get('source')):
            out.append(f'{where}: an `evidence` entry needs `claim` and `source`')
        elif item.get('status') not in EVIDENCE:
            out.append(f'{where}: evidence `status` is one of {", ".join(EVIDENCE)}')


def section_gaps(brief, out):
    """The ids of the brief's sections, or None when it has none."""
    if 'sections' not in brief:
        return None
    sections = brief['sections']
    if not isinstance(sections, list) or not sections or not all(isinstance(s, dict) for s in sections):
        out.append('`sections`, when given, lists at least one section, each an object with `id` and `title`')
        return set()
    for section in sections:
        where = f'section {text_of(section.get("id")) or "?"}'
        id_gaps(where, 'id', section.get('id'), out)
        if not text_of(section.get('title')):
            out.append(f'{where}: `title` is required')
    ids = [text_of(s.get('id')) for s in sections]
    if len(set(ids)) != len(ids):
        out.append('section ids repeat')
    return set(ids)


def gaps(brief):
    """Every reason the brief cannot be decided from; empty when it can."""
    out = []
    if not isinstance(brief, dict):
        return ['the brief is a JSON object']
    if not text_of(brief.get('title')):
        out.append('`title` is required')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text_of(brief.get('date'))):
        out.append('`date` is the day the facts were read, as YYYY-MM-DD')
    short('brief', 'intro', brief.get('intro'), MIN_CHARS['intro'], out)
    sections = section_gaps(brief, out)
    decisions = brief.get('decisions')
    if not isinstance(decisions, list) or not decisions:
        out.append('`decisions` lists at least one decision')
        return out
    for decision in decisions:
        decision_gaps(decision, sections, out)
    ids = [text_of(d.get('id')) for d in decisions if isinstance(d, dict)]
    if len(set(ids)) != len(ids):
        out.append('decision ids repeat')
    used = {text_of(d.get('section')) for d in decisions if isinstance(d, dict)}
    for unused in sorted((sections or set()) - used):
        out.append(f'section {unused}: no decision is in it')
    return out


def inline(value):
    """Escape, then allow `code`, **bold**, *emphasis* and [text](https://…) links, which open beside the report."""
    codes = []

    def held(match):
        codes.append(match.group(1))
        return f'\x00{len(codes) - 1}\x00'

    # Code is set aside first and put back last: an asterisk in it is an asterisk, and bold may run across it.
    text = re.sub(r'`([^`]+)`', held, html.escape(text_of(value).replace('\x00', ''), quote=True))
    text = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'(?<![\w*])\*([^\s*](?:[^*]*[^\s*])?)\*(?![\w*])', r'<em>\1</em>', text)
    text = re.sub(r'\[([^\]]+)\]\((https?://[^\s)]+)\)',
                  r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>', text)
    return re.sub(r'\x00(\d+)\x00', lambda match: f'<code>{codes[int(match.group(1))]}</code>', text)


def bare(value):
    """The text without its markup: for the bottom bar, the review and the answers."""
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text_of(value)).replace('`', '').replace('**', '')
    return re.sub(r'(?<![\w*])\*([^\s*](?:[^*]*[^\s*])?)\*(?![\w*])', r'\1', text)


def plain(value):
    """The text without its markup, escaped: for the list beside the text."""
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


def example_html(example):
    parts = [f'<figcaption>{inline(example["label"])}</figcaption>']
    if text_of(example.get('text')):
        parts.append(prose(example['text']))
    if text_of(example.get('code')):
        parts.append(f'<pre><code>{html.escape(example["code"].strip(chr(10)))}</code></pre>')
    return '<figure class="example">' + ''.join(parts) + '</figure>'


def field(label, value):
    if not text_of(value):
        return ''
    return f'<div class="field"><h4>{label}</h4>{prose(value)}</div>'


def fact(label, value):
    if not text_of(value):
        return ''
    return f'<dt>{label}</dt><dd>{prose(value)}</dd>'


def option_html(option, recommended, index):
    """One option: five parts under its choice, in the same order in every option so that they line up side by side."""
    mark = '<span class="tag rec">Recommended</span>' if recommended else ''
    facts = ''.join(fact(label, option.get(name)) for label, name in (
        ('What the user sees', 'user_visible'), ('Compatibility', 'compatibility'), ('Risk', 'risk'),
        ('What it costs', 'cost'), ('Can it be undone', 'reversible')))
    example = example_html(option['example']) if 'example' in option else ''
    key = html.escape(option['key'], quote=True)
    return f'''<section class="opt" data-option="{key}">
<label class="pick"><input type="radio" name="d{index}" value="{key}"><span class="key">{inline(option['key'])}</span><span class="name">{inline(option['name'])}</span>{mark}<span class="tag yours">Your answer</span></label>
<div class="part">{prose(option['what'])}</div>
<div class="part"><h5>After</h5>{prose(option['after'])}{example}</div>
<div class="part"><h5>Benefits</h5>{bullets(option['benefits'])}</div>
<div class="part"><h5>Drawbacks</h5>{bullets(option['drawbacks'])}</div>
<dl class="part facts">{facts}</dl>
</section>'''


def evidence_html(decision):
    rows = decision.get('evidence') or []
    unchecked = [u for u in decision.get('not_checked') or [] if text_of(u)]
    if not rows and not unchecked:
        return ''
    items = ''.join(f'<li><span class="status {r["status"]}">{r["status"]}</span> {inline(r["claim"])} '
                    f'<span class="source">{inline(r["source"])}</span></li>' for r in rows)
    out = f'<h4>What this rests on</h4><ul class="evidence">{items}</ul>' if rows else ''
    if unchecked:
        out += '<h4>Not checked</h4>' + bullets(unchecked)
    return f'<details class="evidence"><summary>Evidence and limits</summary>{out}</details>'


def decision_html(decision, index, section, first):
    recommendation = decision['recommendation']
    picked = recommendation['option']
    names = {o['key']: o['name'] for o in decision['options']}
    options = ''.join(option_html(o, o['key'] == picked, index) for o in decision['options'])
    blocking = decision.get('blocking', 'medium')
    badge = '<span class="badge high">Blocks work</span>' if blocking == 'high' else ''
    tracker = decision.get('tracker')
    tracked = f'<p class="source">Tracked in {inline(tracker)}</p>' if text_of(tracker) else ''
    # The section's background is shown once, above its first decision. Each later decision offers it in place,
    # filled by the page when it is opened, so that a long brief does not carry it once per decision.
    section_id = html.escape(section['id'], quote=True)
    background = ''
    if text_of(section.get('background')) and not first:
        background = (f'<details class="bg" data-from="bg-{section_id}"><summary>Background for this section: '
                      f'{inline(section["title"])}</summary></details>')
    waits = bullets(decision.get('blocks'))
    extras = bullets(recommendation.get('assumptions'))
    changes = bullets(recommendation.get('would_change_if'))
    ident = html.escape(decision['id'], quote=True)
    tags = html.escape(' '.join(decision.get('tags', [])), quote=True)
    return f'''<article class="card" id="{ident}" data-section="{section_id}" data-blocking="{blocking}" data-tags="{tags}">
<h3 class="head" title="Click to collapse or open this decision"><button type="button" class="tw" aria-expanded="true" aria-label="Collapse or open {ident}"></button><span class="id">{inline(decision['id'])}</span><span class="ttl">{inline(decision['title'])}</span>{badge}<span class="chip">To decide</span><span class="sum"></span></h3>
<div class="body">
<p class="question">{inline(decision['question'])}</p>{tracked}{background}
<div class="two"><div class="field"><h4>What this is</h4>{prose(decision['what_it_is'])}</div>
<div class="field"><h4>How it works today</h4>{prose(decision['today'])}{example_html(decision['example'])}</div></div>
<div class="two">{field('The problem', decision['problem'])}{field('Why it is yours to decide', decision['why_yours'])}</div>
{'<div class="field"><h4>What waits on it</h4>' + waits + '</div>' if waits else ''}
<h4>The options</h4><div class="opts n{len(decision['options'])}">{options}</div>
{field('If nothing is decided', decision['if_nothing'])}
<section class="recommendation"><h4>Recommendation: {inline(picked)}, {inline(names[picked])}</h4>{prose(recommendation['why'])}
{'<h5>It assumes</h5>' + extras if extras else ''}
{'<h5>It would change if</h5>' + changes if changes else ''}</section>
<div class="field"><h4>After you answer</h4>{bullets(decision['after_answer'])}</div>
{evidence_html(decision)}
<div class="yours"><h4>Your answer</h4><p class="chosen" aria-live="polite"></p>
<label for="note{index}">A note for this decision (optional)</label>
<textarea id="note{index}" data-note="{index}" rows="2" maxlength="2000"></textarea>
<div class="act"><button type="button" class="confirm primary">Confirm</button><button type="button" class="confirm-next">Confirm and next</button></div></div>
</div></article>'''


def laid_out(brief):
    """The brief's sections, each with its decisions, in the order the page shows them."""
    sections = brief.get('sections') or [ONE_SECTION]
    out = []
    for section in sections:
        mine = [d for d in brief['decisions'] if 'sections' not in brief or d['section'] == section['id']]
        out.append((section, mine))
    return out


def section_html(section, decisions, start, whole):
    ident = html.escape(section['id'], quote=True)
    intro = f'<p class="secintro">{inline(section["intro"])}</p>' if text_of(section.get('intro')) else ''
    background = ''
    if text_of(section.get('background')):
        background = (f'<details class="bg" id="bg-{ident}" open><summary>Background for this section</summary>'
                      f'{prose(section["background"])}</details>')
    cards = ''.join(decision_html(d, start + i, section, i == 0) for i, d in enumerate(decisions))
    here = 'in this brief' if whole else 'in this section'
    return f'''<section class="sec" id="sec-{ident}" data-section="{ident}">
<h2>{inline(section['title'])}</h2>{intro}{background}
<div class="secbar"><span class="count"></span><button type="button" class="confirmall">Answer every decision {here} with its selected option</button></div>
{cards}</section>'''


def nav_html(layout, flat):
    groups = []
    for section, decisions in layout:
        ident = html.escape(section['id'], quote=True)
        links = ''.join(
            f'<li><a href="#{html.escape(d["id"], quote=True)}" data-card="{html.escape(d["id"], quote=True)}">'
            f'<span class="dot"></span><span class="ci">{plain(d["id"])}</span><span class="ct">{plain(d["title"])}</span></a></li>'
            for d in decisions)
        head = '' if flat else (f'<a class="sec" href="#sec-{ident}"><span>{plain(section["title"])}</span>'
                                '<span class="n"></span></a><div class="mini"><i></i></div>')
        # Only the section the reader is in lists its decisions; the page's script opens that one.
        folded = '' if flat else ' class="hidden"'
        groups.append(f'<div class="ns" data-section="{ident}">{head}<ol{folded}>{links}</ol></div>')
    return f'<nav class="side{" flat" if flat else ""}" id="nav" aria-label="Decisions">{"".join(groups)}</nav>'


def index_html(layout, flat, count):
    rows = []
    for section, decisions in layout:
        if not flat:
            rows.append(f'<li class="group">{inline(section["title"])}</li>')
        for d in decisions:
            picked = d['recommendation']['option']
            name = next(o['name'] for o in d['options'] if o['key'] == picked)
            blocks = ' · blocks work' if d.get('blocking', 'medium') == 'high' else ''
            rows.append(f'<li><a href="#{html.escape(d["id"], quote=True)}">{inline(d["id"])}</a> {inline(d["question"])}'
                        f'<span class="rec">Recommended: <strong>{inline(picked)}</strong>, {inline(name)}{blocks}</span></li>')
    opened = ' open' if count <= INDEX_OPEN_UP_TO else ''
    noun = 'decision' if count == 1 else f'{count} decisions'
    return (f'<details class="index"{opened}><summary>The {noun} at a glance</summary>'
            f'<ol class="index">{"".join(rows)}</ol></details>')


def filter_html(decisions):
    choices = [('all', 'All decisions'), ('todo', 'Not answered'), ('done', 'Answered'),
               ('changed', 'Changed from the recommendation'), ('noted', 'With a note')]
    if any(d.get('blocking', 'medium') == 'high' for d in decisions):
        choices.append(('high', 'Blocks work'))
    for tag in sorted({t for d in decisions for t in d.get('tags', [])}):
        choices.append((f'tag:{tag}', f'Tagged: {tag}'))
    return ''.join(f'<option value="{value}">{label}</option>' for value, label in choices)


def page_part(name):
    with open(os.path.join(HERE, name), encoding='utf-8') as handle:
        return handle.read()


def build(brief):
    """Names this rendering: a page that is open asks the server for it to learn that the brief was corrected."""
    digest = hashlib.sha256()
    for part in (json.dumps(brief, sort_keys=True), page_part('page.css'), page_part('page.js')):
        digest.update(part.encode())
    return digest.hexdigest()[:12]


HOW = '''<div class="how"><ul>
<li><strong>Every decision you have not answered is open.</strong> Click an option to answer it: the decision collapses to one line that shows your answer, and the next one moves up. The recommended option is preselected, and counts only once you click it or confirm it.</li>
<li><strong>Click a title</strong> to collapse or open a decision. Pressing <kbd>u</kbd> undoes the answer you just gave; <kbd>?</kbd> lists the other keys.</li>
<li><strong>Your answers are saved as you go.</strong> When you are done, or want to stop, choose <strong>Review and send</strong>. What you leave open stays open.</li>
</ul></div>'''

KEYS = '''<dialog id="keysdlg" aria-labelledby="keystitle"><h2 id="keystitle">Keyboard</h2><dl class="keys">
<dt><kbd>j</kbd> <kbd>k</kbd></dt><dd>The next and the previous decision</dd>
<dt><kbd>1</kbd> to <kbd>9</kbd></dt><dd>Answer the current decision with that option</dd>
<dt><kbd>c</kbd></dt><dd>Answer with the selected option and go to the next decision to answer</dd>
<dt><kbd>n</kbd></dt><dd>The next decision you have not answered</dd>
<dt><kbd>u</kbd></dt><dd>Undo the answer you just gave</dd>
<dt><kbd>o</kbd></dt><dd>Collapse or open the current decision</dd>
<dt><kbd>/</kbd></dt><dd>Search</dd>
<dt><kbd>Esc</kbd></dt><dd>Leave a field, or close the list of decisions</dd></dl>
<div class="row"><button type="button" id="keysclose">Close</button></div></dialog>'''

REVIEW = '''<dialog id="dlg" aria-labelledby="dlgtitle"><h2 id="dlgtitle">Review and send</h2>
<p id="count"></p><ul id="summary"></ul>
<p><button type="button" id="rest">Choose the recommendation for every decision I have not answered</button></p>
<p>Your answers are saved as you go. Sending tells the agent that you are done; you can keep answering and send again.</p>
<p><button type="button" id="send" class="primary" disabled>Send my answers</button></p><p id="status" class="outcome" role="status" aria-live="polite"></p>
<details id="fallback"><summary>The same answers as text</summary>
<p>To paste into the conversation or a tracker. A copy of the report that is not being served has nowhere else to send them.</p>
<textarea id="as-text" rows="3" readonly></textarea><p><button type="button" id="copy">Copy</button></p></details>
<div class="row"><button type="button" id="close">Back to the decisions</button></div></dialog>'''


def render(brief):
    layout = laid_out(brief)
    decisions = [d for _, mine in layout for d in mine]
    count = len(decisions)
    flat = 'sections' not in brief
    style, script = page_part('page.css'), page_part('page.js')
    sections, start = [], 0
    for section, mine in layout:
        sections.append(section_html(section, mine, start, flat))
        start += len(mine)
    project = f' · {inline(brief["project"])}' if text_of(brief.get('project')) else ''
    looks = ' '.join(name for name, on in (('few', count < FILTER_FROM), ('nonav', flat and count < NAV_FROM)) if on)
    # What the page's script needs, and nothing more. "</" is escaped so no
    # string in a brief can close the element early.
    data = json.dumps({
        'key': f'{brief["title"]}|{brief["date"]}', 'build': build(brief),
        'sections': [{'id': s['id']} for s, _ in layout],
        'decisions': [{'id': d['id'], 'section': s['id'], 'title': bare(d['title']),
                       'recommended': d['recommendation']['option'],
                       'names': {o['key']: bare(o['name']) for o in d['options']}}
                      for s, mine in layout for d in mine]}).replace('</', '<\\/')
    return f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{html.escape(brief['title'])}</title><style>{style}</style></head><body class="{looks}">
<header class="top">
<button type="button" id="navbtn" aria-expanded="false" aria-controls="nav" aria-label="The list of decisions">&#9776;<span class="lbl"> Decisions</span></button>
<span class="name">{inline(brief['title'])}</span>
<div class="progress"><div class="bar"><i id="pbar"></i></div><span id="ptext">0 of {count} answered</span></div>
<select id="filter" aria-label="Which decisions to show">{filter_html(decisions)}</select>
<input type="search" id="q" placeholder="Search" aria-label="Search the decisions">
<button type="button" id="expandall">Expand all</button><button type="button" id="collapseall">Collapse all</button>
<span class="spacer"></span>
<button type="button" id="keysbtn" aria-label="Keyboard shortcuts">?</button>
<button type="button" id="review" class="review primary">Review and send</button>
<div id="stale" role="status"><span>This report was updated after you opened it. Your answers are saved.</span><button type="button" id="reload">Reload</button></div>
</header>
<div class="layout">
{nav_html(layout, flat)}
<div class="scrim" id="scrim"></div>
<main>
<div class="intro"><h1>{inline(brief['title'])}</h1>
<p class="meta">{count} decision{'s' if count != 1 else ''} · facts read {inline(brief['date'])}{project}</p>
{prose(brief['intro'])}
{HOW}
{index_html(layout, flat, count)}</div>
{''.join(sections)}
<p id="empty" class="hidden">No decision matches the filter or the search.</p>
<div class="end"><p id="endnote"></p><button type="button" class="review primary">Review and send</button></div>
</main></div>
<footer class="dock" aria-label="The decision you are on">
<button type="button" id="prev" title="The previous decision (k)">&#9664; Prev</button><button type="button" id="nextc" title="The next decision (j)">Next &#9654;</button>
<div class="where"><b id="dTitle">&#160;</b><small id="dSub">&#160;</small></div>
<span id="save" role="status"></span>
<button type="button" id="nextopen" title="The next decision you have not answered (n)">Next to decide</button>
<button type="button" id="cnext" class="primary" title="Answer with the selected option and go to the next decision you have not answered (c)">Confirm and next</button>
</footer>
{REVIEW}
{KEYS}
<script type="application/json" id="brief-data">{data}</script><script>{script}</script></body></html>
'''


def main(argv):
    check_only = len(argv) == 3 and argv[1] == '--check'
    if not check_only and len(argv) != 3:
        sys.stderr.write(__doc__)
        return 64
    source = argv[2] if check_only else argv[1]
    with open(source, encoding='utf-8') as handle:
        brief = json.load(handle)
    missing = gaps(brief)
    if missing:
        sys.stderr.write(f'{source}: {len(missing)} gap(s); the brief cannot be decided from as written\n')
        for line in missing:
            sys.stderr.write(f'  - {line}\n')
        return 2
    if check_only:
        return 0
    with open(argv[2], 'w', encoding='utf-8') as handle:
        handle.write(render(brief))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
