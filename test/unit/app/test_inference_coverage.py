import ast
import os
import re

import galaxy.model

LIB = os.path.dirname(os.path.dirname(os.path.dirname(galaxy.model.__file__)))
CLIENTS = {
    "AnthropicModel",
    "AnthropicProvider",
    "AsyncOpenAI",
    "GoogleModel",
    "GoogleProvider",
    "OpenAI",
    "OpenAIChatModel",
    "OpenAIProvider",
    "OpenAIResponsesModel",
}
CANDIDATE = re.compile(r"\b(" + "|".join(sorted(CLIENTS | {"Agent"})) + r")\b")
ALLOWED = {
    ("galaxy/agents/base.py", "_build_model"),
    ("galaxy/webapps/galaxy/api/plugins.py", "_open_ai_adapter"),
}


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "partial" and node.args:
        return _name(node.args[0])
    return None


def _model_constructions(source):
    tree = ast.parse(source)
    functions: dict[ast.AST, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                functions.setdefault(child, node.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _name(node.func)
            function = functions.get(node)
            if name in CLIENTS or (name == "partial" and _name(node) in CLIENTS):
                yield function, ast.unparse(node)[:80]
            elif name == "Agent":
                model = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "model"), None)
                if not (isinstance(model, ast.Call) and _name(model.func) == "_get_model"):
                    yield function, ast.unparse(node)[:80]


def test_inference_clients_only_built_where_governed():
    found = []
    for directory, _, files in os.walk(os.path.join(LIB, "galaxy")):
        for file in files:
            if file.endswith(".py"):
                path = os.path.join(directory, file)
                with open(path) as f:
                    source = f.read()
                if CANDIDATE.search(source):
                    relative = os.path.relpath(path, LIB)
                    for function, call in _model_constructions(source):
                        if (relative, function) not in ALLOWED:
                            found.append(f"{relative}:{function}: {call}")
    assert not found, "Inference clients built outside the governed paths:\n" + "\n".join(found)
