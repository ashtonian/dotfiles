"""Parts of a page that every report draws the same way. base.css styles them."""
import html

from .text import bullets, inline, prose, text_of


def example_html(example):
    """One concrete case: a label, then text, code or both."""
    parts = [f'<figcaption>{inline(example["label"])}</figcaption>']
    if text_of(example.get('text')):
        parts.append(prose(example['text']))
    if text_of(example.get('code')):
        parts.append(f'<pre><code>{html.escape(example["code"].strip(chr(10)))}</code></pre>')
    return '<figure class="example">' + ''.join(parts) + '</figure>'


def evidence_list(rows):
    """Each claim with how it was established and where."""
    items = ''.join(f'<li><span class="status {r["status"]}">{r["status"]}</span> {inline(r["claim"])} '
                    f'<span class="source">{inline(r["source"])}</span></li>' for r in rows)
    return f'<ul class="evidence">{items}</ul>'


def evidence_html(rows, unchecked):
    """What a claim rests on and what was not checked, folded away under one line. Empty when there is neither."""
    rows = rows or []
    unchecked = [u for u in unchecked or [] if text_of(u)]
    if not rows and not unchecked:
        return ''
    out = f'<h4>What this rests on</h4>{evidence_list(rows)}' if rows else ''
    if unchecked:
        out += '<h4>Not checked</h4>' + bullets(unchecked)
    return f'<details class="evidence"><summary>Evidence and limits</summary>{out}</details>'
