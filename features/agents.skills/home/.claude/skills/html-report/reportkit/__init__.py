"""What the reports share: the text a source may hold, the checks on it, the parts of a page and the server.

html-report and decision-brief each render one kind of report from a JSON source. Both put base.css, beside this
file, ahead of their own stylesheet, so one set of colours and text styles serves every report.
"""
import importlib.util
import os
import sys


def stylesheet():
    """The styles every report starts from."""
    with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'base.css'), encoding='utf-8') as handle:
        return handle.read()


def beside(path, name):
    """The module `name`.py beside the file at `path`, under a name of its own.

    Every report's folder has a render.py. A plain `import render` gives each of them whichever was imported first
    in the process.
    """
    folder = os.path.dirname(os.path.realpath(path))
    known = f'{os.path.basename(folder).replace("-", "_")}_{name}'
    if known not in sys.modules:
        spec = importlib.util.spec_from_file_location(known, os.path.join(folder, f'{name}.py'))
        module = importlib.util.module_from_spec(spec)
        sys.modules[known] = module
        spec.loader.exec_module(module)
    return sys.modules[known]
