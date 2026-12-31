#!/usr/bin/env python3
"""Render a decision brief as one self-contained HTML file.

    render.py <brief.json> <out.html>     validate, then write the report
    render.py --check <brief.json>        validate only

A decision that lacks its context does not render: the checks below are the
skill's rule that a reader who has not seen the project in a month can decide
from the report alone. Exit status 2 lists every gap; fix the content, never
pad it.

The reader answers in the report: each option is a choice, each decision takes
a note, and one button sends the answers. serve.py receives them; a copy opened
from disk has nowhere to send, so it offers the same answers as text instead.
"""
import html
import json
import re
import sys

# The least a field can hold and still explain something. Below these a
# decision is a label, which is the failure this renderer exists to refuse.
MIN_CHARS = {'intro': 80, 'what_it_is': 150, 'today': 100, 'problem': 100, 'why_yours': 40, 'if_nothing': 40,
             'option.what': 80, 'option.after': 60, 'recommendation.why': 100}
BLOCKING = ('high', 'medium', 'low')
EVIDENCE = ('verified', 'reported', 'inferred')


def text_of(value):
    return value.strip() if isinstance(value, str) else ''


def short(where, name, value, floor, out):
    size = len(text_of(value))
    if size < floor:
        out.append(f'{where}: `{name}` has {size} characters; it needs at least {floor} to explain itself')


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


def decision_gaps(decision, out):
    if not isinstance(decision, dict):
        out.append('a decision is an object')
        return
    where = f'decision {text_of(decision.get("id")) or "?"}'
    for name in ('id', 'title'):
        if not text_of(decision.get(name)):
            out.append(f'{where}: `{name}` is required')
    question = text_of(decision.get('question'))
    if not question.endswith('?'):
        out.append(f'{where}: `question` states the decision as one question ending in "?"')
    for name in ('what_it_is', 'today', 'problem', 'why_yours', 'if_nothing'):
        short(where, name, decision.get(name), MIN_CHARS[name], out)
    example_gaps(where, decision.get('example'), out)
    blocking = decision.get('blocking', 'medium')
    if blocking not in BLOCKING:
        out.append(f'{where}: `blocking` is one of {", ".join(BLOCKING)}')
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
    after = decision.get('after_answer')
    if not isinstance(after, list) or not [a for a in after if text_of(a)]:
        out.append(f'{where}: `after_answer` lists what happens once it is answered')
    for item in decision.get('evidence', []):
        if not isinstance(item, dict) or not text_of(item.get('claim')) or not text_of(item.get('source')):
            out.append(f'{where}: an `evidence` entry needs `claim` and `source`')
        elif item.get('status') not in EVIDENCE:
            out.append(f'{where}: evidence `status` is one of {", ".join(EVIDENCE)}')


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
    decisions = brief.get('decisions')
    if not isinstance(decisions, list) or not decisions:
        out.append('`decisions` lists at least one decision')
        return out
    for decision in decisions:
        decision_gaps(decision, out)
    ids = [text_of(d.get('id')) for d in decisions if isinstance(d, dict)]
    if len(set(ids)) != len(ids):
        out.append('decision ids repeat')
    return out


def inline(value):
    """Escape, then allow `code`, **bold** and [text](https://…) links."""
    escaped = html.escape(text_of(value), quote=True)
    escaped = re.sub(r'`([^`]+)`', r'<code>\1</code>', escaped)
    escaped = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', escaped)
    escaped = re.sub(r'\[([^\]]+)\]\((https?://[^\s)]+)\)', r'<a href="\2">\1</a>', escaped)
    return escaped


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
    return f'<div class="fact"><dt>{label}</dt><dd>{prose(value)}</dd></div>'


def option_html(option, recommended, index):
    mark = ' <span class="pick">recommended</span>' if recommended else ''
    facts = ''.join(field(label, option.get(name)) for label, name in (
        ('What the user sees', 'user_visible'), ('Compatibility', 'compatibility'), ('Risk', 'risk'),
        ('What it costs', 'cost'), ('Can it be undone', 'reversible')))
    example = example_html(option['example']) if 'example' in option else ''
    key = html.escape(option['key'], quote=True)
    return f'''<section class="option{' chosen' if recommended else ''}" data-option="{key}">
<h4><label class="choose"><input type="radio" name="d{index}" value="{key}"> <span class="key">{inline(option['key'])}</span>
{inline(option['name'])}</label>{mark}</h4>
{prose(option['what'])}
<div class="after"><h5>After</h5>{prose(option['after'])}</div>
{example}
<div class="pair"><div><h5>Benefits</h5>{bullets(option['benefits'])}</div>
<div><h5>Drawbacks</h5>{bullets(option['drawbacks'])}</div></div>
<dl>{facts}</dl>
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
    return f'<details><summary>Evidence and limits</summary>{out}</details>'


def decision_html(decision, index):
    recommendation = decision['recommendation']
    picked = recommendation['option']
    options = ''.join(option_html(o, o['key'] == picked, index) for o in decision['options'])
    tracker = decision.get('tracker')
    tracked = f' <span class="tracker">{inline(tracker)}</span>' if text_of(tracker) else ''
    waits = bullets(decision.get('blocks'))
    extras = bullets(recommendation.get('assumptions'))
    changes = bullets(recommendation.get('would_change_if'))
    return f'''<article id="{html.escape(decision['id'], quote=True)}" data-decision="{index}">
<header><p class="id">{inline(decision['id'])}{tracked}</p><h2>{inline(decision['title'])}</h2>
<p class="question">{inline(decision['question'])}</p></header>
<h3>What this is</h3>{prose(decision['what_it_is'])}
<h3>How it works today</h3>{prose(decision['today'])}
{example_html(decision['example'])}
<h3>The problem</h3>{prose(decision['problem'])}
<h3>Why it is yours to decide</h3>{prose(decision['why_yours'])}
{'<h3>What waits on it</h3>' + waits if waits else ''}
<h3>The options</h3>{options}
<h3>If nothing is decided</h3>{prose(decision['if_nothing'])}
<section class="recommendation"><h3>Recommendation: {inline(picked)}</h3>{prose(recommendation['why'])}
{'<h5>It assumes</h5>' + extras if extras else ''}
{'<h5>It would change if</h5>' + changes if changes else ''}</section>
<h3>After you answer</h3>{bullets(decision['after_answer'])}
{evidence_html(decision)}
<div class="yours"><h3>Your answer</h3><p class="chosen-line" data-chosen="{index}">Nothing chosen yet: pick an option above.</p>
<label for="note{index}">A note for this decision (optional)</label>
<textarea id="note{index}" data-note="{index}" rows="2" maxlength="2000"></textarea></div>
</article>'''


STYLE = '''
:root{--bg:#fff;--fg:#1c1e21;--muted:#5b6370;--line:#d9dde3;--soft:#f5f6f8;--accent:#0b5fa5;--good:#1a7f37;--bad:#b3261e;--warn:#9a6700}
@media(prefers-color-scheme:dark){:root{--bg:#15171a;--fg:#e6e8eb;--muted:#9aa3ae;--line:#30353c;--soft:#1e2126;--accent:#6cb6ff;--good:#57c26b;--bad:#ff8a80;--warn:#e3b341}}
*{box-sizing:border-box}body{margin:0;overflow-wrap:break-word;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:58rem;margin:0 auto;padding:2rem 1.25rem 5rem}h1{font-size:1.9rem;line-height:1.2;margin:0 0 .4rem}
h2{font-size:1.5rem;line-height:1.25;margin:.2rem 0 .3rem}h3{font-size:1.05rem;margin:1.7rem 0 .4rem;color:var(--accent)}
h4{font-size:1.05rem;margin:0 0 .5rem}h5{font-size:.8rem;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);margin:.9rem 0 .25rem}
p{margin:.5rem 0}ul{margin:.4rem 0;padding-left:1.25rem}li{margin:.2rem 0}a{color:var(--accent)}
code{font:.9em ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--soft);padding:.08em .3em;border-radius:4px}
code{overflow-wrap:anywhere}pre{background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:.8rem 1rem;overflow-x:auto;max-width:100%}pre code{background:none;padding:0;overflow-wrap:normal}
.meta,.id,.source,.tracker{color:var(--muted);font-size:.9rem}.question{font-size:1.1rem;font-weight:600;margin:.3rem 0 0}
table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.95rem}th,td{border-bottom:1px solid var(--line);padding:.5rem .6rem;text-align:left;vertical-align:top}
th{color:var(--muted);font-weight:600}article{border-top:3px solid var(--line);margin-top:3rem;padding-top:1.5rem}
.option{border:1px solid var(--line);border-radius:10px;padding:1rem 1.1rem;margin:.8rem 0}.option.chosen{border-color:var(--accent);box-shadow:inset 3px 0 0 var(--accent)}
.key{display:inline-block;min-width:1.7rem;text-align:center;border:1px solid var(--line);border-radius:6px;padding:0 .35rem;margin-right:.3rem;font-weight:700}
.pick{font-size:.75rem;color:var(--accent);border:1px solid var(--accent);border-radius:999px;padding:.05rem .5rem;margin-left:.4rem;vertical-align:middle}
.after{border-left:3px solid var(--line);padding-left:.8rem;margin:.6rem 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:1.2rem}
@media(max-width:40rem){.pair{grid-template-columns:1fr}table,tbody,tr,td{display:block}thead{display:none}tr{border-bottom:1px solid var(--line);padding:.5rem 0}td{border:0;padding:.1rem 0}td[data-label]::before{content:attr(data-label) ": ";color:var(--muted)}}.pair>div{min-width:0}.fact{display:grid;grid-template-columns:11rem 1fr;gap:.6rem;border-top:1px solid var(--line);padding:.35rem 0}
@media(max-width:40rem){.fact{grid-template-columns:1fr;gap:0}}dl{margin:.6rem 0 0}dt{color:var(--muted);font-size:.9rem}dd{margin:0}dd p{margin:0}
.example{margin:.8rem 0;background:var(--soft);border-radius:8px;padding:.7rem 1rem}.example figcaption{font-size:.8rem;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
.example pre{background:var(--bg)}.recommendation{background:var(--soft);border-left:4px solid var(--accent);border-radius:0 8px 8px 0;padding:.4rem 1.1rem 1rem;margin-top:1.5rem}
.recommendation h3{margin-top:.8rem}details{margin-top:1.2rem;border:1px solid var(--line);border-radius:8px;padding:.5rem 1rem}summary{cursor:pointer;color:var(--muted)}
.evidence{list-style:none;padding:0}.status{font-size:.72rem;text-transform:uppercase;letter-spacing:.04em;border-radius:4px;padding:.05rem .35rem;margin-right:.3rem;border:1px solid}
.status.verified{color:var(--good)}.status.reported{color:var(--warn)}.status.inferred{color:var(--bad)}
.badge{font-size:.75rem;border:1px solid var(--line);border-radius:999px;padding:.05rem .5rem;white-space:nowrap}.badge.high{color:var(--bad);border-color:var(--bad)}
.reply{margin-top:3rem;border-top:3px solid var(--line);padding-top:1.5rem}
.bar{position:sticky;top:0;z-index:2;display:flex;gap:1rem;justify-content:space-between;align-items:center;background:var(--bg);border-bottom:1px solid var(--line);padding:.5rem 1.25rem;font-size:.9rem}
.how{background:var(--soft);border-radius:8px;padding:.6rem 1rem}.choose{cursor:pointer;display:inline}.choose input{width:1.15rem;height:1.15rem;vertical-align:-.15rem;margin-right:.35rem;accent-color:var(--accent)}
.option.picked{border-color:var(--good);box-shadow:inset 4px 0 0 var(--good);background:var(--soft)}.yours{margin-top:1.5rem;border-top:1px dashed var(--line);padding-top:.2rem}
.chosen-line{font-weight:600}label[for]{display:block;color:var(--muted);font-size:.9rem;margin-top:.6rem}
textarea{width:100%;font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:.5rem .6rem}
button{font:inherit;color:inherit;background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:.5rem .9rem;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--bg);font-weight:600}button:disabled{opacity:.5;cursor:default}
#summary{list-style:none;padding:0}#summary li{border-bottom:1px solid var(--line);padding:.35rem 0}#summary li.open{color:var(--muted)}
.outcome{display:block;margin-top:.8rem;font-weight:600;border:1px solid;border-radius:8px;padding:.6rem .9rem}.outcome:empty{display:none}
.outcome.good{color:var(--good)}.outcome.bad{color:var(--bad)}
@media print{article{break-before:page}details{display:block}details>*{display:block}a{color:inherit}.bar,button,.how{display:none}}
'''


SCRIPT = """
(function () {
  var brief = JSON.parse(document.getElementById('brief-data').textContent);
  var slot = 'decision-brief:' + brief.key;
  var state = {};
  try { state = JSON.parse(localStorage.getItem(slot) || '{}'); } catch (e) { state = {}; }
  var send = document.getElementById('send');
  var status = document.getElementById('status');
  var asText = document.getElementById('as-text');

  function save() { try { localStorage.setItem(slot, JSON.stringify(state)); } catch (e) { /* private mode */ } }
  function entry(i) { return state[brief.decisions[i].id] || {}; }
  function set(i, values) {
    var id = brief.decisions[i].id, now = state[id] || {};
    Object.keys(values).forEach(function (k) { now[k] = values[k]; });
    state[id] = now; save(); show();
  }
  function lines() {
    return brief.decisions.map(function (d, i) {
      var e = entry(i);
      if (!e.option) { return null; }
      return d.id + ': ' + e.option + (e.note ? '  (' + e.note.replace(/\\s+/g, ' ') + ')' : '');
    }).filter(Boolean);
  }
  function show() {
    var answered = 0, summary = document.getElementById('summary');
    summary.innerHTML = '';
    brief.decisions.forEach(function (d, i) {
      var e = entry(i), article = document.querySelector('article[data-decision="' + i + '"]');
      article.querySelectorAll('.option').forEach(function (card) {
        card.classList.toggle('picked', card.getAttribute('data-option') === e.option);
      });
      var line = document.querySelector('[data-chosen="' + i + '"]');
      var item = document.createElement('li'), link = document.createElement('a');
      link.href = '#' + d.id; link.textContent = d.id; item.appendChild(link);
      if (e.option) {
        answered += 1;
        var name = d.names[e.option];
        line.textContent = 'You chose ' + e.option + ': ' + name + (e.option === d.recommended ? ' (the recommendation).' : '.');
        item.appendChild(document.createTextNode(': ' + e.option + ', ' + name + (e.note ? ' · note: ' + e.note : '')));
      } else {
        line.textContent = 'Nothing chosen yet: pick an option above.';
        item.appendChild(document.createTextNode(': not answered'));
        item.className = 'open';
      }
      summary.appendChild(item);
    });
    var total = brief.decisions.length;
    document.getElementById('progress').textContent = answered + ' of ' + total + ' answered';
    document.getElementById('count').textContent = answered === total
      ? 'All ' + total + ' are answered.'
      : answered + ' of ' + total + ' answered. The rest stay open: you can send now and answer them later.';
    send.disabled = answered === 0;
    asText.value = lines().join('\\n');
  }

  brief.decisions.forEach(function (d, i) {
    var e = entry(i);
    document.querySelectorAll('input[name="d' + i + '"]').forEach(function (radio) {
      radio.checked = radio.value === e.option;
      radio.addEventListener('change', function () { set(i, { option: radio.value }); });
    });
    var note = document.querySelector('[data-note="' + i + '"]');
    note.value = e.note || '';
    note.addEventListener('input', function () { set(i, { note: note.value.trim() }); });
  });
  document.getElementById('rest').addEventListener('click', function () {
    brief.decisions.forEach(function (d, i) {
      if (!entry(i).option) {
        set(i, { option: d.recommended });
        document.querySelectorAll('input[name="d' + i + '"]').forEach(function (radio) {
          radio.checked = radio.value === d.recommended;
        });
      }
    });
  });
  document.getElementById('copy').addEventListener('click', function () {
    asText.focus(); asText.select();
    try { document.execCommand('copy'); } catch (e) { /* the text stays selected */ }
  });
  send.addEventListener('click', function () {
    var answers = brief.decisions.map(function (d, i) {
      var e = entry(i);
      return e.option ? { id: d.id, option: e.option, note: e.note || '' } : null;
    }).filter(Boolean);
    function failed(why) {
      status.className = 'outcome bad';
      status.textContent = why + ' Your choices are kept in this browser. They are below as text: copy them into the conversation.';
      document.getElementById('fallback').open = true;
      send.disabled = false;
    }
    if (location.protocol === 'file:') { failed('This copy was opened from a file, so it has nowhere to send.'); return; }
    send.disabled = true; status.className = 'outcome'; status.textContent = 'Sending…';
    fetch('answers', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ answers: answers }) })
      .then(function (reply) { return reply.json().then(function (body) { return { ok: reply.ok, body: body }; }); })
      .then(function (result) {
        if (!result.ok) { failed('The answers were refused: ' + (result.body.error || 'unknown reason') + '.'); return; }
        status.className = 'outcome good';
        status.textContent = 'Sent: ' + result.body.answered + ' answered, ' + result.body.unanswered + ' left open. You can close this page.';
      })
      .catch(function () { failed('The report is no longer being served, so nothing was sent.'); });
  });
  show();
})();
"""


def render(brief):
    decisions = brief['decisions']
    rows = ''.join(
        f'<tr><td><a href="#{html.escape(d["id"], quote=True)}">{inline(d["id"])}</a></td><td>{inline(d["question"])}</td>'
        f'<td data-label="Recommended"><strong>{inline(d["recommendation"]["option"])}</strong></td>'
        f'<td data-label="Blocks work"><span class="badge {d.get("blocking", "medium")}">{d.get("blocking", "medium")}</span></td></tr>'
        for d in decisions)
    project = f' · {inline(brief["project"])}' if text_of(brief.get('project')) else ''
    count = len(decisions)
    # What the page's script needs, and nothing more. "</" is escaped so no
    # string in a brief can close the element early.
    data = json.dumps({'key': f'{brief["title"]}|{brief["date"]}', 'decisions': [
        {'id': d['id'], 'recommended': d['recommendation']['option'],
         'names': {o['key']: o['name'] for o in d['options']}} for d in decisions]}).replace('</', '<\\/')
    return f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(brief['title'])}</title><style>{STYLE}</style></head><body>
<nav class="bar"><span id="progress">0 of {count} answered</span><a href="#answer">Review and send</a></nav><main>
<h1>{inline(brief['title'])}</h1>
<p class="meta">{count} decision{'s' if count != 1 else ''} · facts read {inline(brief['date'])}{project}</p>
{prose(brief['intro'])}
<p class="how">Choose an option in each decision, add a note where you want one, then send them all from the end of the page.
Your choices are kept in this browser as you go.</p>
<table><thead><tr><th>Decision</th><th>The question</th><th>Recommended</th><th>Blocks work</th></tr></thead><tbody>{rows}</tbody></table>
{''.join(decision_html(d, i) for i, d in enumerate(decisions))}
<section class="reply" id="answer"><h2>Review and send</h2>
<p id="count"></p><ul id="summary"></ul>
<p><button type="button" id="rest">Choose the recommendation for every decision I have not answered</button></p>
<p><button type="button" id="send" class="primary" disabled>Send my answers</button> </p><p id="status" class="outcome" role="status" aria-live="polite"></p>
<details id="fallback"><summary>The same answers as text</summary>
<p>For a copy that is not being served: copy this into the conversation.</p>
<textarea id="as-text" rows="{count + 1}" readonly></textarea><p><button type="button" id="copy">Copy</button></p></details>
</section>
</main><script type="application/json" id="brief-data">{data}</script><script>{SCRIPT}</script></body></html>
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
