"""Замеры кода для отчёта без сторонних пакетов (только стандартная библиотека).

Считает по каждому модулю: строки кода, число функций, самую длинную функцию, среднюю и максимальную
цикломатическую сложность (по McCabe, как radon cc: 1 + ветвления), а также связность внутри проекта:
сколько модулей проекта импортирует модуль (fan-out) и сколько модулей проекта импортируют его (fan-in).

    python tools/metrics.py                      # таблица по всем модулям budget/ и ui/
    python tools/metrics.py budget/parsers       # только по папке или файлу
    python tools/metrics.py --functions budget/categorize.py   # сложность каждой функции
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path.cwd()   # запускать из корня проекта (или из копии на нужном теге, см. docs/metrics.md)
PACKAGES = ("budget", "ui")

# Узлы, каждый из которых добавляет одну ветку (так же считает radon)
BRANCHES = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With,
            ast.AsyncWith, ast.Assert, ast.comprehension, ast.match_case)


def own_nodes(func: ast.AST):
    """Узлы функции без вложенных функций: у вложенной функции своя сложность (как в radon)."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def complexity(func: ast.AST) -> int:
    score = 1
    for node in own_nodes(func):
        if isinstance(node, BRANCHES):
            score += 1
            if isinstance(node, ast.comprehension):
                score += len(node.ifs)
        elif isinstance(node, ast.BoolOp):
            score += len(node.values) - 1
    return score


def code_lines(source: str) -> int:
    """Строки без пустых и без комментариев."""
    return sum(1 for line in source.splitlines() if line.strip() and not line.strip().startswith("#"))


def module_name(path: Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def project_imports(tree: ast.Module, name: str, is_package: bool) -> set[str]:
    """Имена модулей проекта, которые импортирует модуль (относительные импорты раскрываются)."""
    package = name if is_package else name.rpartition(".")[0]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join(parent + ([base] if base else []))
            found.add(base)
            found.update(f"{base}.{a.name}" for a in node.names)
    return found


def sql_calls(tree: ast.Module) -> int:
    """Сколько раз модуль сам выполняет SQL (вызовы .execute/.executemany/.executescript)."""
    return sum(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr in ("execute", "executemany", "executescript") for n in ast.walk(tree))


def functions(tree: ast.Module):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def analyse(paths: list[Path]) -> dict[str, dict]:
    stats = {}
    for path in paths:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        name = module_name(path)
        funcs = list(functions(tree))
        scores = [complexity(f) for f in funcs]
        lengths = [(f.end_lineno - f.lineno + 1, f.name) for f in funcs]
        stats[name] = {
            "path": path,
            "loc": code_lines(source),
            "funcs": len(funcs),
            "classes": sum(isinstance(n, ast.ClassDef) for n in ast.walk(tree)),
            "longest": max(lengths, default=(0, "")),
            "cc_max": max(scores, default=0),
            "cc_avg": sum(scores) / len(scores) if scores else 0.0,
            "sql": sql_calls(tree),
            "imports": project_imports(tree, name, path.name == "__init__.py"),
            "per_function": sorted(zip(scores, [f.name for f in funcs], [n for n, _ in lengths]), reverse=True),
        }
    names = set(stats)
    for name, s in stats.items():
        s["fan_out"] = sorted(m for m in s["imports"] & names if m != name)
    for name, s in stats.items():
        s["fan_in"] = sorted(other for other, o in stats.items() if name in o["fan_out"])
    return stats


def collect(targets: list[str]) -> list[Path]:
    roots = [ROOT / t for t in targets] or [ROOT / p for p in PACKAGES]
    files = []
    for r in roots:
        files.extend(sorted(r.rglob("*.py")) if r.is_dir() else [r])
    return files


def main(argv: list[str]) -> None:
    per_function = "--functions" in argv
    targets = [a for a in argv if not a.startswith("--")]
    stats = analyse(collect([]))   # связность считается по всему проекту, а показываются только нужные модули
    if targets:
        shown = {module_name(path) for path in collect(targets)}
        stats = {name: s for name, s in stats.items() if name in shown}
    if per_function:
        print("| Модуль | Функция | Сложность | Строк |\n|---|---|---|---|")
        for name, s in stats.items():
            for score, func, length in s["per_function"]:
                print(f"| {name} | {func} | {score} | {length} |")
        return
    print("| Модуль | Строк кода | Классов | Функций | Самая длинная функция | CC средн. | CC макс. | Импортирует | Импортируют его | SQL-вызовов |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for name, s in sorted(stats.items()):
        length, func = s["longest"]
        print(f"| {name} | {s['loc']} | {s['classes']} | {s['funcs']} | {func} ({length}) | {s['cc_avg']:.1f} | "
              f"{s['cc_max']} | {len(s['fan_out'])} | {len(s['fan_in'])} | {s['sql']} |")
    total = sum(s["loc"] for s in stats.values())
    all_scores = [score for s in stats.values() for score, _, _ in s["per_function"]]
    print(f"\nИтого: {total} строк кода, {len(all_scores)} функций, "
          f"средняя сложность {sum(all_scores) / max(len(all_scores), 1):.2f}, "
          f"функций со сложностью > 10: {sum(x > 10 for x in all_scores)}, "
          f"модулей с SQL: {sum(s['sql'] > 0 for s in stats.values())}, SQL-вызовов: {sum(s['sql'] for s in stats.values())}")


if __name__ == "__main__":
    main(sys.argv[1:])
