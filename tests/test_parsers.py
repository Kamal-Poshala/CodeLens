from __future__ import annotations

from collections.abc import Callable

from codelens.models import FileAnalysis

Parse = Callable[[str, str], FileAnalysis]


def fn(analysis: FileAnalysis, qualified: str):  # type: ignore[no-untyped-def]
    return next(f for f in analysis.functions if f.qualified_name == qualified)


# ---------------------------------------------------------------- Python
PY_SOURCE = '''\
"""Module docstring."""
import os
import numpy as np
from collections import OrderedDict as OD
from . import sibling
from ..core.models import A, B
from pkg import *


class Service(Base, metaclass=Meta):
    """A service."""

    def handle(self, request, retries=3, *args, **kwargs):
        # a comment
        if request and retries:
            return [x for x in args if x]
        elif retries:
            pass
        try:
            pass
        except ValueError:
            pass
        def helper():
            return 1 if request else 2
        return helper

    @staticmethod
    def build(cls_name):
        match cls_name:
            case "a":
                return 1
            case _:
                return 2


async def top_level(a, *, b):
    while a:
        a -= 1
'''


def test_python_structure(parse: Parse) -> None:
    result = parse("app/service.py", PY_SOURCE)
    assert [c.name for c in result.classes] == ["Service"]
    service = result.classes[0]
    assert service.bases == ["Base"]
    assert service.methods == ["handle", "build"]
    assert service.has_docstring

    names = [f.qualified_name for f in result.functions]
    assert names == ["Service.handle", "Service.handle.helper", "Service.build", "top_level"]
    assert fn(result, "Service.handle").is_method
    assert not fn(result, "Service.handle.helper").is_method
    assert not fn(result, "top_level").has_docstring


def test_python_complexity(parse: Parse) -> None:
    result = parse("app/service.py", PY_SOURCE)
    # if + `and` + comprehension for + comprehension if + elif + except = 6, +1
    assert fn(result, "Service.handle").complexity == 7
    # the nested function's ternary is counted for helper only
    assert fn(result, "Service.handle.helper").complexity == 2
    assert fn(result, "Service.build").complexity == 3  # two case clauses
    assert fn(result, "top_level").complexity == 2


def test_python_parameters_skip_self_and_separators(parse: Parse) -> None:
    result = parse("app/service.py", PY_SOURCE)
    assert fn(result, "Service.handle").parameters == 4  # request, retries, *args, **kwargs
    assert fn(result, "Service.build").parameters == 1
    assert fn(result, "top_level").parameters == 2  # `*` is not a parameter


def test_python_imports(parse: Parse) -> None:
    result = parse("app/service.py", PY_SOURCE)
    simplified = [(i.module, i.level, i.names, i.is_wildcard) for i in result.imports]
    assert simplified == [
        ("os", 0, [], False),
        ("numpy", 0, [], False),
        ("collections", 0, ["OrderedDict"], False),
        ("", 1, ["sibling"], False),
        ("core.models", 2, ["A", "B"], False),
        ("pkg", 0, [], True),
    ]


def test_python_line_counts(parse: Parse) -> None:
    result = parse("m.py", "x = 1\n\n# only a comment\ny = 2  # trailing\n")
    assert (result.lines.total, result.lines.code, result.lines.comment, result.lines.blank) == (
        4,
        2,
        1,
        1,
    )


def test_syntax_errors_are_flagged_not_fatal(parse: Parse) -> None:
    result = parse("broken.py", "def ok():\n    return 1\n\ndef broken(:\n")
    assert result.has_syntax_errors
    assert "ok" in [f.name for f in result.functions]


# ------------------------------------------------------------ JavaScript
JS_SOURCE = """\
import React, { useState as useS } from 'react';
import * as utils from './utils';
const fs = require('fs');
export * from '../shared/index.js';

/** Adds things. */
export function add(a, b = 1, ...rest) {
  if (a && b ?? rest) { return 1; }
  switch (a) { case 1: break; case 2: break; default: break; }
  return rest.map((x) => x * 2);
}

const double = (n) => (n > 0 ? n * 2 : 0);

class Widget extends React.Component {
  render() {
    for (const item of this.items) {
      try { item(); } catch (e) { log(e); }
    }
  }
  onClick = () => {};
}

const api = { fetch: function () { return 1; } };
"""


def test_javascript_structure(parse: Parse) -> None:
    result = parse("src/app.js", JS_SOURCE)
    names = [f.qualified_name for f in result.functions]
    # the inline `(x) => x * 2` callback is not reported as its own function
    assert names == ["add", "double", "Widget.render", "Widget.onClick", "fetch"]
    assert result.classes[0].bases == ["React.Component"]
    assert result.classes[0].methods == ["render", "onClick"]
    assert fn(result, "add").has_docstring
    assert not fn(result, "double").has_docstring


def test_javascript_complexity_and_params(parse: Parse) -> None:
    result = parse("src/app.js", JS_SOURCE)
    # if + && + ?? + two cases (default not counted) = 5, +1
    assert fn(result, "add").complexity == 6
    assert fn(result, "add").parameters == 3
    assert fn(result, "double").complexity == 2
    assert fn(result, "Widget.render").complexity == 3  # for-of + catch


def test_javascript_imports(parse: Parse) -> None:
    result = parse("src/app.js", JS_SOURCE)
    simplified = [(i.module, i.names, i.is_wildcard) for i in result.imports]
    assert simplified == [
        ("react", ["default", "useState"], False),
        ("./utils", ["*"], False),
        ("fs", [], False),
        ("../shared/index.js", [], True),
    ]


# ------------------------------------------------------------------ Java
JAVA_SOURCE = """\
package com.acme.app;

import java.util.List;
import static java.lang.Math.max;
import com.acme.core.*;

/** The service. */
public class OrderService extends BaseService implements Runnable, AutoCloseable {
    public OrderService(int size) {}

    // not javadoc
    int process(List<String> items, String mode) {
        if (items != null && !items.isEmpty()) {}
        for (String s : items) {}
        switch (mode) { case "a" -> {} case "b" -> {} default -> {} }
        try { run(); } catch (RuntimeException e) {}
        return items.size() > 0 ? 1 : 0;
    }

    public void run() {}
    public void close() {}
}

interface Repository extends Iterable<String> {}
"""


def test_java_structure(parse: Parse) -> None:
    result = parse("src/main/java/com/acme/app/OrderService.java", JAVA_SOURCE)
    assert result.package == "com.acme.app"
    order = result.classes[0]
    assert order.qualified_name == "OrderService"
    assert order.bases == ["BaseService", "Runnable", "AutoCloseable"]
    assert order.methods == ["OrderService", "process", "run", "close"]
    assert order.has_docstring
    assert result.classes[1].bases == ["Iterable<String>"]
    assert not fn(result, "OrderService.process").has_docstring


def test_java_complexity(parse: Parse) -> None:
    result = parse("OrderService.java", JAVA_SOURCE)
    process = fn(result, "OrderService.process")
    # if + && + for + two cases + catch + ternary = 7, +1
    assert process.complexity == 8
    assert process.parameters == 2


def test_java_imports(parse: Parse) -> None:
    result = parse("OrderService.java", JAVA_SOURCE)
    simplified = [(i.module, i.names, i.is_wildcard) for i in result.imports]
    assert simplified == [
        ("java.util.List", [], False),
        ("java.lang.Math", ["max"], False),
        ("com.acme.core", [], True),
    ]
