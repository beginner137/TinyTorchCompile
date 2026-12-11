"""Subprocess backend. Frontend emission is independent of MLIR tool execution."""
from dataclasses import dataclass
from pathlib import Path
import os
import shlex
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]


class CompilationError(RuntimeError):
    pass


def tool(name):
    path = str(Path(os.environ['LLVM_BIN']) / name) if 'LLVM_BIN' in os.environ else shutil.which(name)
    if not path or not Path(path).is_file():
        raise CompilationError(f'Missing {name}; set LLVM_BIN to the LLVM bin directory')
    return path


def mini_opt():
    path = Path(os.environ.get('MINI_TRITON_OPT', ROOT / 'build/mini-triton-opt'))
    if not path.is_file():
        raise CompilationError(f'Missing {path}; build the mini-triton-opt CMake target first')
    return str(path)


def run(command, source):
    try:
        result = subprocess.run(command, input=source, text=True, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        detail = getattr(error, 'stderr', None) or str(error)
        raise CompilationError(f'{shlex.join(command)}\n{detail}') from error
    return result.stdout


def compile_thread_ir(thread_ir, *, target='sm_80'):
    """Shared NVIDIA pipeline, also used by the original standalone walkthrough."""
    if target != 'sm_80':
        raise ValueError('only target="sm_80" is supported')
    lines = thread_ir.strip().splitlines()
    if not lines or lines[0] != 'module {' or lines[-1] != '}':
        raise CompilationError('expected a plain builtin.module from the MiniTriton pass')
    device = '\n'.join(['module {', '  gpu.module @device {'] +
                       ['  ' + line for line in lines[1:-1]] + ['  }', '}']) + '\n'
    pipeline = ('builtin.module(convert-func-to-llvm,gpu.module(convert-gpu-to-nvvm),'
                'convert-arith-to-llvm,reconcile-unrealized-casts)')
    nested = run([tool('mlir-opt'), f'--pass-pipeline={pipeline}'], device)
    lines = nested.strip().splitlines()
    if lines[:2] != ['module {', '  gpu.module @device {'] or lines[-2:] != ['  }', '}']:
        raise CompilationError('expected exactly one converted device module')
    body = '\n'.join(line[2:] for line in lines[2:-2])
    if any(word in body for word in ('gpu.', 'func.func', 'arith.', 'unrealized_conversion_cast')):
        raise CompilationError('device body was not fully converted to LLVM + NVVM')
    nvvm = 'module attributes {llvm.target_triple = "nvptx64-nvidia-cuda"} {\n' + body + '\n}\n'
    llvm_ir = run([tool('mlir-translate'), '--mlir-to-llvmir'], nvvm)
    run([tool('opt'), '-passes=verify', '-disable-output'], llvm_ir)
    ptx = run([tool('llc'), '-mtriple=nvptx64-nvidia-cuda', f'-mcpu={target}', '-O2', '-filetype=asm'], llvm_ir)
    if 'define { i32' not in llvm_ir or 'ret { i32' not in llvm_ir:
        raise CompilationError('LLVM IR lost the struct-returning device function')
    if '.entry' in ptx or '.visible .func' not in ptx or '.target sm_80' not in ptx:
        raise CompilationError('expected an sm_80 device function, not a kernel')
    return device, nested, nvvm, llvm_ir, ptx


@dataclass(frozen=True)
class CompilationResult:
    ttir: str
    ttgir: str
    thread_ir: str
    nvvm: str
    llvm_ir: str
    ptx: str
    ast_dump: str
    threads_per_block: int


def compile_ttir(frontend, *, target='sm_80', size_per_thread=2):
    if target != 'sm_80':
        raise ValueError('only target="sm_80" is supported')
    if type(size_per_thread) is not int or size_per_thread <= 0:
        raise ValueError('size_per_thread must be a positive integer')
    per_warp = 32 * size_per_thread
    if frontend.elements % per_warp:
        raise ValueError(f'{frontend.elements} elements must be a multiple of 32 * size_per_thread '
                         f'({per_warp}) to cover full NVIDIA warps exactly')
    warps = frontend.elements // per_warp
    if not 1 <= warps <= 32:
        raise ValueError('layout requires 1..32 full warps (at most 1024 threads)')
    ttgir = run([mini_opt(), f'--mini-to-gpu=size-per-thread={size_per_thread} num-warps={warps}'], frontend.ttir)
    thread_ir = run([mini_opt(), '--mini-gpu-to-llvm'], ttgir)
    _, _, nvvm, llvm_ir, ptx = compile_thread_ir(thread_ir, target=target)
    return CompilationResult(frontend.ttir, ttgir, thread_ir, nvvm, llvm_ir, ptx,
                             frontend.ast_dump, warps * 32)
