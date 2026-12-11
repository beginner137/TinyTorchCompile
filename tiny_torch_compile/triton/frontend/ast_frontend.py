"""Restricted Python AST -> textual MiniTTIR. No function body is executed."""
import ast
from dataclasses import dataclass
import inspect
import re
import textwrap


class FrontendError(ValueError):
    pass


@dataclass(frozen=True)
class RangeValue:
    start: int
    end: int


@dataclass(frozen=True)
class FrontendResult:
    ttir: str
    ast_dump: str
    name: str
    elements: int


class TTIRVisitor(ast.NodeVisitor):
    def __init__(self, globals_):
        self.globals = globals_
        self.locals = {}
        self.range = None
        self.returned = None
        self.in_function = False

    def fail(self, node, message):
        raise FrontendError(f'line {getattr(node, "lineno", "?")}: {message}')

    def generic_visit(self, node):
        self.fail(node, f'unsupported AST node: {type(node).__name__}')

    def visit_FunctionDef(self, node):
        if self.in_function:
            self.fail(node, 'nested function definitions are unsupported')
        self.in_function = True
        args = node.args
        if (args.posonlyargs or args.args or args.kwonlyargs or args.vararg or
                args.kwarg or args.defaults or args.kw_defaults or node.returns or
                node.type_comment or getattr(node, 'type_params', [])):
            self.fail(node, 'only unannotated, zero-argument functions are supported')
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', node.name):
            self.fail(node, 'function name must be an ASCII identifier')
        if any(not isinstance(d, ast.Name) or d.id != 'jit' for d in node.decorator_list):
            self.fail(node, 'only the @jit decorator is supported')
        for statement in node.body:
            if self.returned is not None:
                self.fail(statement, 'statements after return are unsupported')
            self.visit(statement)
        if self.returned is None:
            self.fail(node, 'function must return one tl.arange tensor')
        return self.returned

    def visit_Assign(self, node):
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name) or node.type_comment:
            self.fail(node, 'assignment requires one simple name')
        name = node.targets[0].id
        if name in self.locals:
            self.fail(node, 'reassignment is unsupported')
        value = self.visit(node.value)
        if type(value) is not int and not isinstance(value, RangeValue):
            self.fail(node, 'only integer constants and range tensors may be assigned')
        self.locals[name] = value

    def visit_Return(self, node):
        if node.value is None:
            self.fail(node, 'return requires a range tensor')
        value = self.visit(node.value)
        if not isinstance(value, RangeValue):
            self.fail(node, 'only a range tensor may be returned')
        self.returned = value

    def visit_Name(self, node):
        from mini_triton import language
        if node.id in self.locals:
            return self.locals[node.id]
        if self.globals.get(node.id) is language:
            return language
        self.fail(node, f'unknown name {node.id!r}; only locals and mini_triton.language are supported')

    def visit_Constant(self, node):
        if type(node.value) is not int:  # bool is intentionally not an integer here.
            self.fail(node, 'only integer constants are supported')
        if not -(2**31) <= node.value < 2**31:
            self.fail(node, 'integer constant must fit signed i32')
        return node.value

    def visit_Attribute(self, node):
        from mini_triton import language
        if self.visit(node.value) is not language or node.attr != 'arange':
            self.fail(node, 'only tl.arange is supported')
        return language.arange

    def visit_Call(self, node):
        from mini_triton import language
        if self.visit(node.func) is not language.arange:
            self.fail(node, 'only tl.arange calls are supported')
        if len(node.args) != 2 or node.keywords:
            self.fail(node, 'tl.arange requires exactly two positional integer bounds')
        start, end = map(self.visit, node.args)
        if type(start) is not int or type(end) is not int:
            self.fail(node, 'tl.arange bounds must be compile-time integers')
        if start != 0 or end <= start:
            self.fail(node, 'this lowering requires start = 0 and end > 0')
        if self.range is not None:
            self.fail(node, 'only one tl.arange operation per function is supported')
        self.range = RangeValue(start, end)
        return self.range


def emit_ttir(function):
    """Retrieve source without executing it; validate every body node before emission."""
    if not inspect.isfunction(function):
        raise FrontendError('@jit requires a Python function')
    if function.__code__.co_freevars:
        raise FrontendError('closure captures are unsupported; use local integer assignments')
    try:
        source = textwrap.dedent(inspect.getsource(function))
    except (OSError, TypeError) as error:
        raise FrontendError('function source is unavailable; define it in a Python file') from error
    tree = ast.parse(source, type_comments=True)
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise FrontendError('expected one synchronous FunctionDef')
    definition = tree.body[0]
    value = TTIRVisitor(function.__globals__).visit(definition)
    length = value.end - value.start
    tensor = f'tensor<{length}xi32>'
    ttir = (
        f'module {{\n  func.func @{definition.name}() -> {tensor} {{\n'
        f'    %range = "mini.make_range"() {{start = {value.start} : i64, '
        f'end = {value.end} : i64}} : () -> {tensor}\n'
        f'    return %range : {tensor}\n  }}\n}}\n'
    )
    return FrontendResult(ttir, ast.dump(definition, indent=2), definition.name, length)
