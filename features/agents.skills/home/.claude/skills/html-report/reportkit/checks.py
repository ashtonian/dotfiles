"""Checks every report makes on its source. Each adds what is wrong, and where, to the list it is given."""
import re
import sys

from .text import text_of

EVIDENCE = ('verified', 'reported', 'inferred')
# An id is a link target, so it holds nothing a URL would need escaped.
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')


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


def id_gaps(where, name, value, page_ids, page_prefixes, out):
    """An id names one part of the page. `page_ids` and `page_prefixes` are the names the page gives its own parts."""
    found = text_of(value)
    if not found:
        out.append(f'{where}: `{name}` is required')
    elif not ID.fullmatch(found):
        out.append(f'{where}: `{name}` is letters, digits, ".", "_" and "-", starting with a letter or digit')
    elif found in page_ids or found.startswith(page_prefixes):
        out.append(f'{where}: `{name}` {found!r} is a name the page uses for one of its own parts; choose another')


def evidence_gaps(where, evidence, out):
    if not isinstance(evidence, list):
        out.append(f'{where}: `evidence` is a list of entries, each with `claim`, `source` and `status`')
        return
    for item in evidence:
        if not isinstance(item, dict) or not text_of(item.get('claim')) or not text_of(item.get('source')):
            out.append(f'{where}: an `evidence` entry needs `claim` and `source`')
        elif item.get('status') not in EVIDENCE:
            out.append(f'{where}: evidence `status` is one of {", ".join(EVIDENCE)}')


def write_gaps(path, missing, verdict):
    """Say every reason a source was refused. `verdict` is what it cannot be used for as written."""
    sys.stderr.write(f'{path}: {len(missing)} gap(s); {verdict}\n')
    for line in missing:
        sys.stderr.write(f'  - {line}\n')
