"""Static API probe for an unofficial Eitaa client library. Run it on the library's SOURCE tree.

  python tools/eitaa_probe.py /path/to/Fnc-Eitaa > probe.txt

It only PARSES the .py files with `ast`: it never imports or executes the target code, never
touches the network, and prints no assignment values (only names, plus http(s) URL constants).
Purpose: show the real class/method signatures and how the library stores its session, so the
gateway adapter is written against facts instead of guesses.

Second mode (print library SOURCE text; the library is open source, your session is never read):
  python tools/eitaa_probe.py SRC --defs fnceitaa/account_client.py
        list every def/class incl. private ones, with line numbers
  python tools/eitaa_probe.py SRC --show fnceitaa/enums.py  fnceitaa/session.py \
        fnceitaa/account_client.py:AccountClient.__init__,AccountClient.connect
        print a whole file (<=400 lines), named classes/methods, or line ranges like 1-63
"""
import ast
import os
import re
import sys

SKIP_DIRS = {".git", "tests", "test", "examples", "docs", "research", "scripts", "tools", "node_modules",
             "__pycache__", ".venv", "venv", "build", "dist"}
WATCH = ("keyring", "dpapi", "secretstorage", "AESGCM", "getpass", "input(", "os.environ", "tempfile",
         "sqlite3", "aiohttp", "httpx", "requests", "websockets", "pyav", "import av")
MAX_LINES_PER_MODULE = 140


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def sig(fn):
    prefix = "async def " if isinstance(fn, ast.AsyncFunctionDef) else "def "
    try:
        args = ast.unparse(fn.args)
    except Exception:  # noqa: BLE001
        args = "..."
    ret = ""
    if fn.returns is not None:
        try:
            ret = " -> " + ast.unparse(fn.returns)
        except Exception:  # noqa: BLE001
            ret = ""
    return "%s%s(%s)%s" % (prefix, fn.name, args, ret)


def first_line(node):
    doc = ast.get_docstring(node) or ""
    return doc.strip().splitlines()[0][:110] if doc.strip() else ""


def describe_module(path, rel, out):
    src = read(path)
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        out.append("  !! cannot parse (%s)" % exc.__class__.__name__)
        return
    lines = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            lines.append("  class %s(%s)  %s" % (node.name, bases, first_line(node)))
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if m.name.startswith("_") and m.name != "__init__":
                        continue
                    deco = "".join("@%s " % ast.unparse(d) for d in m.decorator_list)
                    lines.append("      %s%s" % (deco, sig(m)))
                elif isinstance(m, ast.AnnAssign) and isinstance(m.target, ast.Name) and not m.target.id.startswith("_"):
                    lines.append("      field %s: %s" % (m.target.id, ast.unparse(m.annotation)))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            lines.append("  %s  %s" % (sig(node), first_line(node)))
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    v = node.value
                    if isinstance(v, ast.Constant) and isinstance(v.value, str) and re.match(r"https?://", v.value):
                        lines.append("  const %s = %r" % (t.id, v.value))   # endpoint URLs are useful and not secret
                    else:
                        lines.append("  const %s  (value not printed)" % t.id)
        elif isinstance(node, ast.Assign) or isinstance(node, ast.AnnAssign):
            pass
    if tree and any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets)
                    for n in tree.body):
        for n in tree.body:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets):
                try:
                    lines.insert(0, "  __all__ = %s" % ast.unparse(n.value)[:600])
                except Exception:  # noqa: BLE001
                    pass
    if len(lines) > MAX_LINES_PER_MODULE:
        lines = lines[:MAX_LINES_PER_MODULE] + ["  ... (%d more lines cut)" % (len(lines) - MAX_LINES_PER_MODULE)]
    out.extend(lines or ["  (no public names)"])
    hits = sorted({w for w in WATCH if w in src})
    if hits:
        out.append("  uses: " + ", ".join(hits))


def exceptions_in(tree_paths):
    found = []
    for rel, path in tree_paths:
        try:
            tree = ast.parse(read(path))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.ClassDef) and any(re.search(r"(Error|Exception)$", ast.unparse(b)) for b in n.bases):
                found.append("%s: %s(%s)" % (rel, n.name, ", ".join(ast.unparse(b) for b in n.bases)))
    return found


def git_head(root):
    head = read(os.path.join(root, ".git", "HEAD")).strip()
    if head.startswith("ref:"):
        return read(os.path.join(root, ".git", head[5:].strip())).strip() or "(ref not found)"
    return head or "(no .git directory: tell me which commit/archive you downloaded)"


def _find(tree, dotted):
    scope, node = tree.body, None
    for part in dotted.split("."):
        node = next((n for n in scope if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and n.name == part), None)
        if node is None:
            return None
        scope = getattr(node, "body", [])
    return node


def _emit(lines, start, end, out, cap):
    chunk = lines[start - 1:end]
    for i, line in enumerate(chunk[:cap], start):
        out.append("%5d  %s" % (i, line))
    if len(chunk) > cap:
        out.append("       ... (%d more lines cut)" % (len(chunk) - cap))


def show_spec(root, spec, out):
    path, _, selection = spec.partition(":")
    src = read(os.path.join(root, path))
    out.append("\n##### %s" % spec)
    if not src:
        out.append("!! file not found or unreadable")
        return
    lines = src.splitlines()
    if not selection:
        _emit(lines, 1, len(lines), out, 400)
        return
    try:
        tree = ast.parse(src)
    except SyntaxError:
        out.append("!! cannot parse")
        return
    for name in selection.split(","):
        rng = re.fullmatch(r"(\d+)-(\d+)", name.strip())
        if rng:                                   # a plain line range, e.g. 1-63 (module constants)
            a, b = int(rng.group(1)), int(rng.group(2))
            out.append("\n--- lines %d-%d" % (a, b))
            _emit(lines, a, b, out, 200)
            continue
        node = _find(tree, name.strip())
        if node is None:
            out.append("\n--- %s: NOT FOUND" % name)
            continue
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        out.append("\n--- %s (lines %d-%d)" % (name, start, node.end_lineno))
        _emit(lines, start, node.end_lineno, out, 160)


def defs_of(root, path, out):
    src = read(os.path.join(root, path))
    out.append("\n##### defs of %s" % path)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        out.append("!! cannot parse or not found")
        return
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append("  L%-5d %s" % (node.lineno, sig(node)))
        elif isinstance(node, ast.ClassDef):
            out.append("  L%-5d class %s" % (node.lineno, node.name))


def main(argv):
    if len(argv) < 2 or not os.path.isdir(argv[1]):
        print("usage: python tools/eitaa_probe.py /path/to/library-source [--defs FILE...] [--show SPEC...]", file=sys.stderr)
        return 2
    root = os.path.abspath(argv[1])
    rest = argv[2:]
    if rest:
        out, mode = ["== SOURCE VIEW of %s  commit: %s" % (os.path.basename(root), git_head(root))], None
        for token in rest:
            if token in ("--show", "--defs"):
                mode = token
            elif mode == "--show":
                show_spec(root, token, out)
            elif mode == "--defs":
                defs_of(root, token, out)
            else:
                print("unexpected argument: " + token, file=sys.stderr)
                return 2
        print("\n".join(out))
        return 0
    out = ["== PROBE of %s" % os.path.basename(root), "commit: %s" % git_head(root)]
    lic = read(os.path.join(root, "LICENSE")).strip().splitlines()[:3]
    out.append("license: " + (" | ".join(l.strip() for l in lic) if lic else "(no LICENSE file)"))
    pp = read(os.path.join(root, "pyproject.toml"))
    if pp:
        try:
            import tomllib
            data = tomllib.loads(pp).get("project", {})
            out.append("pyproject: name=%s version=%s requires-python=%s" % (data.get("name"), data.get("version"), data.get("requires-python")))
            out.append("dependencies: %s" % data.get("dependencies"))
        except Exception as exc:  # noqa: BLE001
            out.append("pyproject: unreadable (%s)" % exc.__class__.__name__)
    files = []
    for d, dirs, fs in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for f in sorted(fs):
            if f.endswith(".py"):
                p = os.path.join(d, f)
                files.append((os.path.relpath(p, root), p))
    out.append("\n== FILES (%d)" % len(files))
    for rel, p in files:
        out.append("  %5d  %s" % (read(p).count("\n") + 1, rel))
    out.append("\n== PUBLIC API (signatures only)")
    for rel, p in files:
        out.append("\n# " + rel)
        describe_module(p, rel, out)
    out.append("\n== EXCEPTION CLASSES")
    out.extend("  " + e for e in exceptions_in(files)[:80])
    text = "\n".join(out)
    print(text if len(text) < 90000 else text[:90000] + "\n... (cut at 90000 chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
