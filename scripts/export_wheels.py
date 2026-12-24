"""离线交付包导出——按目标平台 RHEL 7.9（glibc 2.17）生成 wheel 目录。

    uv run python scripts/export_wheels.py                    # 导出到 wheels/（默认，含自检）
    uv run python scripts/export_wheels.py --out /tmp/wheels  # 指定输出目录
    uv run python scripts/export_wheels.py --check-only       # 只自检已有输出目录，不下载

流程：`uv export` 按 uv.lock 导出精确 requirements（主依赖，含 hash）→
`pip download` 显式钉 manylinux2014（glibc 2.17）平台标签全量下载 wheel →
没有兼容 wheel 的包（PyPI 只发 sdist）退回第二通道：按 lock hash 校验下载 sdist、
本地构建成纯 wheel（构建产物平台无关）→ 兼容性自检（每个二进制 wheel 的平台标签里
必须存在 glibc <= 2.17 的档位；含 C 扩展且无 manylinux2014 wheel 的包会报错指名）。
产物为一个可直接随源码打包交付的目录：若干 .whl + requirements.lock.txt。

交付侧（RHEL 7.9，离线）安装（目标机需自带 glibc 2.17 构建的 CPython 3.12）：
    python3.12 -m pip install --no-index --find-links wheels/ -r wheels/requirements.lock.txt
    python3.12 -m pip install --no-index --no-deps -e .          # 项目本体（或 cp 源码后直接跑）
退出码：0 正常；1 导出 / 下载 / 自检失败。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 目标平台基线：RHEL 7.9 = glibc 2.17 = manylinux2014。
GLIBC_LIMIT = 17
# 名字别名 → glibc 主版本下限；复合标签（如 manylinux1_x86_64.manylinux_2_28_x86_64）按最低档位判断。
ALIASES = {"manylinux1": 5, "manylinux2010": 12, "manylinux2014": GLIBC_LIMIT}
PLATFORM_FLAGS = ["manylinux2014_x86_64", "manylinux_2_17_x86_64", "any"]


class ExportError(Exception):
    """导出或自检失败：打印后按给定退出码结束。"""


def _run(cmd: list[str], *, cwd: Path | None = None) -> str:
    """执行子进程，失败时抛 ExportError；返回 stdout。"""
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise ExportError(f"命令失败（exit {proc.returncode}）：{' '.join(cmd)}\n{proc.stderr[-2000:]}")
    return proc.stdout


def _pip_cmd() -> list[str]:
    """定位可用的 pip 命令：优先 PATH 上的 pip；uv 管的 venv 没有 pip，退回 `uv run --with pip`。"""
    if shutil.which("pip"):
        return ["pip"]
    uv = shutil.which("uv")
    if uv:
        return [uv, "run", "--with", "pip", "python", "-m", "pip"]
    raise ExportError("找不到 pip，且没有 uv 可兜底")


def export_requirements(out_dir: Path) -> Path:
    """按 uv.lock 导出主依赖的精确 requirements（含 hash），返回文件路径。

    输出目录里已有 requirements.lock.txt 且包集一致时保留现有文件——
    uv export 每次重写会抹掉本地构建 wheel 的补录 hash；包集变了才覆盖。
    """
    req = out_dir / "requirements.lock.txt"
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        tmp = Path(f.name)
    _run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-editable",
            "--no-emit-project",
            "--no-default-groups",
            "-o",
            str(tmp),
        ],
        cwd=PROJECT_ROOT,
    )
    if req.exists() and _entry_set(req) == _entry_set(tmp):
        tmp.unlink()
    else:
        shutil.move(tmp, req)
    return req


def _entry_set(req: Path) -> set[tuple[str, str]]:
    """提取 requirements 文件的（包名, 版本）集合，用于判断包集是否变化。"""
    entries = []
    for line in req.read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.]+)", line)
        if m:
            entries.append((re.sub(r"[-_.]+", "-", m.group(1)).lower(), m.group(2)))
    return set(entries)


def _read_entries(req: Path) -> list[str]:
    """读取 requirements.lock.txt 并按「requirement 行 + 其 hash 续行」分块，保持顺序。

    返回每个块一段文本（requirement 行 + `--hash` 续行合并）；注释行丢弃。
    """
    blocks: list[str] = []
    for line in req.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace() and blocks:
            blocks[-1] += "\n" + line  # hash / 注释续行，归属上一条 requirement
        else:
            blocks.append(line)
    return blocks


def _entry_name(entry: str) -> str:
    """取一条 `name==ver ...` 行的包名（PEP 503 归一）。"""
    return re.sub(r"[-_.]+", "-", entry.split("==")[0].strip()).lower()


def _download_cmd(req_file: Path, out_dir: Path, python_version: str, extra: list[str]) -> list[str]:
    """拼 pip download 命令（钉平台标签；extra 追加 --no-binary 等修饰）。"""
    cmd = _pip_cmd() + [
        "download",
        "-r",
        str(req_file),
        "--only-binary=:all:",
        "--require-hashes",
        "--python-version",
        python_version,
        "--implementation",
        "cp",
        "--abi",
        "cp312",
        "--abi",
        "abi3",
        "--abi",
        "none",
        "-d",
        str(out_dir),
    ]
    for platform in PLATFORM_FLAGS:
        cmd += ["--platform", platform]
    return cmd + extra


def download_wheels(out_dir: Path, python_version: str) -> None:
    """下载 wheel 到 out_dir。

    主通道按平台标签只收 wheel；pip 报「No matching distribution」的包（只有 sdist）
    记入待重建集合，重试直至收敛，再走 `_build_from_sdist` 本地构建。
    """
    entries = _read_entries(out_dir / "requirements.lock.txt")
    sdist_only: set[str] = set()  # 没有兼容 wheel、需要从 sdist 本地构建的包名（归一）
    while True:
        subset = [e for e in entries if _entry_name(e.splitlines()[0]) not in sdist_only]
        if not subset:
            break
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("\n".join(subset) + "\n")
            subset_file = Path(f.name)
        proc = subprocess.run(_download_cmd(subset_file, out_dir, python_version, []), cwd=PROJECT_ROOT, capture_output=True, text=True)
        subset_file.unlink()
        if proc.returncode == 0:
            break
        missing = set(re.findall(r"No matching distribution found for ([A-Za-z0-9._-]+)==", proc.stderr)) | set(
            re.findall(r"Could not find a version that satisfies the requirement ([A-Za-z0-9._-]+)==", proc.stderr)
        )
        missing = {re.sub(r"[-_.]+", "-", n).lower() for n in missing} - sdist_only
        if not missing:
            raise ExportError(f"pip download 失败：\n{proc.stderr[-2000:]}")
        sdist_only |= missing
    if sdist_only:
        print(f"[export_wheels] 以下包没有兼容 wheel，从 sdist 本地构建：{' '.join(sorted(sdist_only))}")
        _build_from_sdist(out_dir, python_version, sdist_only)
        _append_built_hashes(out_dir)  # 无条件补录（已有产物跳过构建，但 hash 必须在 req 里）


def _build_from_sdist(out_dir: Path, python_version: str, names: set[str]) -> None:
    """按 lock hash 校验下载 sdist 并本地构建 wheel（含 C 扩展的会在终检报不兼容）。

    已有同名 wheel 的包跳过重建（pip wheel 每次构建的 zip 时间戳不同、hash 不稳定，
    重建会让已补录的 hash 失效）；构建产物没有 lock hash，构建完成后把 wheel 的
    sha256 补录进 requirements.lock.txt 对应条目，交付侧 hash 校验继续生效。
    """
    existing = {re.sub(r"[-_.]+", "-", w.name.split("-")[0]).lower() for w in out_dir.glob("*.whl")}
    todo = names - existing
    if not todo:
        return
    entries = [e for e in _read_entries(out_dir / "requirements.lock.txt") if _entry_name(e.splitlines()[0]) in todo]
    with tempfile.TemporaryDirectory() as tmp:
        sdist_dir = Path(tmp) / "sdist"
        req_file = Path(tmp) / "sdist.txt"
        req_file.write_text("\n".join(entries) + "\n")
        extra = ["--no-binary=:all:", "--no-deps"]
        _run(_download_cmd(req_file, sdist_dir, python_version, extra), cwd=PROJECT_ROOT)
        sdists = sorted(sdist_dir.iterdir())
        if not sdists:
            raise ExportError(f"sdist 下载为空：{', '.join(sorted(todo))}")
        base = _pip_cmd()
        wheel_args = ["wheel", "--no-deps", "-w", str(out_dir), *map(str, sdists)]
        _run(base + wheel_args if base != ["pip"] else ["pip", *wheel_args], cwd=PROJECT_ROOT)
    _append_built_hashes(out_dir)


def _append_built_hashes(out_dir: Path) -> None:
    r"""把本地构建 wheel 的 sha256 补录进 requirements.lock.txt 对应条目（幂等）。

    重写文件时统一重建续行符（每块除末行外都以 ` \` 结尾），修复历史孤儿 `--hash` 行。
    """
    blocks: list[list[str]] = []
    for b in _read_entries(out_dir / "requirements.lock.txt"):
        lines = [ln[:-1].rstrip() if ln.endswith("\\") else ln.rstrip() for ln in b.splitlines()]
        blocks.append(lines)
    by_name = {re.sub(r"[-_.]+", "-", b[0].split("==")[0].strip()).lower(): i for i, b in enumerate(blocks)}
    for whl in sorted(out_dir.glob("*.whl")):
        name = re.sub(r"[-_.]+", "-", whl.name.split("-")[0]).lower()  # wheel 文件名首段是包名
        if name not in by_name:
            continue
        digest = hashlib.sha256(whl.read_bytes()).hexdigest()
        line = f"    --hash=sha256:{digest}"
        if any(line in ln for ln in blocks[by_name[name]]):
            continue  # 已补录过
        blocks[by_name[name]].append(line)
    out = ["# autogenerated by scripts/export_wheels.py（uv export + 本地构建 wheel 的 hash 补录）"]
    for lines in blocks:
        out += [ln + " \\" for ln in lines[:-1]] + [lines[-1]]
        out.append("")
    (out_dir / "requirements.lock.txt").write_text("\n".join(out))


def _wheel_platform_ok(filename: str) -> bool:
    """判断单个 wheel 是否兼容 glibc <= 2.17：纯 wheel 为 True；二进制 wheel 取复合标签的最低 glibc 档位。"""
    stem = filename[:-4] if filename.endswith(".whl") else filename
    glibc_floor: int | None = None
    for tag in stem.split("-")[-1].split("."):
        if tag == "any":
            return True
        if tag.startswith("musllinux"):
            return False
        m = re.fullmatch(r"manylinux(1|2010|2014)_x86_64", tag)  # 旧式别名
        ver = ALIASES[f"manylinux{m.group(1)}"] if m else None
        if ver is None:
            m = re.fullmatch(r"manylinux_2_(\d+)_x86_64", tag)  # PEP 600
            ver = int(m.group(1)) if m else None
        if ver is None:  # 未识别的平台标签（linux_x86_64 本地构建、macos/win 等）按不兼容处理
            ver = GLIBC_LIMIT + 1
        glibc_floor = ver if glibc_floor is None else min(glibc_floor, ver)
    return glibc_floor is not None and glibc_floor <= GLIBC_LIMIT


def check_wheels(out_dir: Path, req: Path) -> int:
    """自检输出目录：平台兼容性 + requirements 里每个包都有 wheel。返回 wheel 数；失败抛 ExportError。"""
    wheels = sorted(out_dir.glob("*.whl"))
    if not wheels:
        raise ExportError(f"{out_dir} 里没有任何 .whl")
    bad = [w.name for w in wheels if not _wheel_platform_ok(w.name)]
    if bad:
        raise ExportError("发现不兼容 glibc 2.17 的 wheel：\n  " + "\n  ".join(bad))
    # requirements 里的包名（PEP 503 归一）必须都有对应 wheel。
    wheel_names = {re.sub(r"[-_.]+", "-", w.name.split("-")[0]).lower() for w in wheels}
    missing = []
    for line in req.read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==", line)
        if m and re.sub(r"[-_.]+", "-", m.group(1)).lower() not in wheel_names:
            missing.append(m.group(1))
    if missing:
        raise ExportError("以下包在 wheels/ 里没有对应文件：" + " ".join(missing))
    return len(wheels)


def main() -> None:
    """入口：解析参数、导出、下载、自检，打印交付侧安装命令。"""
    parser = argparse.ArgumentParser(description="按 RHEL 7.9（glibc 2.17）导出离线 wheel 目录")
    parser.add_argument("--out", default="wheels", help="输出目录（默认 ./wheels，会先创建）")
    parser.add_argument("--python-version", default="3.12", help="目标机 CPython 版本（默认 3.12）")
    parser.add_argument("--check-only", action="store_true", help="只自检已有输出目录，不重新导出/下载")
    args = parser.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    req = out_dir / "requirements.lock.txt"
    try:
        if not args.check_only:
            export_requirements(out_dir)
            download_wheels(out_dir, args.python_version)
        if not req.exists():
            raise ExportError(f"缺 {req}，先不带 --check-only 跑一次")
        count = check_wheels(out_dir, req)
    except ExportError as e:
        print(f"[export_wheels] 失败：{e}", file=sys.stderr)
        sys.exit(1)

    print(f"[export_wheels] 完成：{out_dir} 共 {count} 个 wheel + requirements.lock.txt")
    print("[export_wheels] 交付侧（RHEL 7.9 离线机）安装：")
    print(f"  python3.12 -m pip install --no-index --find-links {out_dir.name}/ -r {out_dir.name}/requirements.lock.txt")


if __name__ == "__main__":
    main()
