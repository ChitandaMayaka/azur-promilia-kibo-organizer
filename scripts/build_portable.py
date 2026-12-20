#!/usr/bin/env python3
"""Build script for Windows portable (--onedir) distribution of KiboOrganizer.

Pipeline:
  1. Run full offline unit test suite (aborts on any failure).
  2. Invoke PyInstaller with KiboOrganizer.spec (--clean --noconfirm).
  3. Copy external portable directories (data/, assets/, ui/, config/ui_layout.yaml,
     LICENSE, README.md) next to KiboOrganizer.exe — deliberately omitting local
     runs/ and personal protected_rules.yaml so first launch starts clean.
  4. Execute frozen `KiboOrganizer.exe --smoke-test --smoke-test-clean` to prove
     ONNXRuntime, RapidOCR, catalog, UI server, and pywebview all work frozen.
  5. Produce `dist/AzurPromilia-KiboOrganizer-v<version>-win64-portable.zip` and
     matching `.sha256` checksum file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.paths import APP_VERSION


def _run(cmd: list[str], cwd: Path = ROOT, timeout: int | None = None) -> None:
    print(f"\n>>> {' '.join(cmd)}", flush=True)
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    res = subprocess.run(cmd, cwd=str(cwd), env=env, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(f"命令执行失败 (exit={res.returncode}): {' '.join(cmd)}")


def _copy_portable_external_files(dist_app_dir: Path) -> None:
    """Place editable / hot-patchable assets right next to KiboOrganizer.exe."""
    # 1. config/ (ONLY ui_layout.yaml; protected_rules.yaml is auto-bootstrapped cleanly on first launch!)
    cfg_dst = dist_app_dir / "config"
    cfg_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "config" / "ui_layout.yaml", cfg_dst / "ui_layout.yaml")

    # 2. data/ (kibo_catalog.json + default_rules.yaml)
    data_dst = dist_app_dir / "data"
    if data_dst.exists():
        shutil.rmtree(data_dst)
    shutil.copytree(ROOT / "data", data_dst)

    # 3. assets/ (templates + pixel_icons + app_icon.ico)
    assets_dst = dist_app_dir / "assets"
    if assets_dst.exists():
        shutil.rmtree(assets_dst)
    shutil.copytree(ROOT / "assets", assets_dst)

    # 4. ui/ (index.html + styles.css + app.js)
    ui_dst = dist_app_dir / "ui"
    if ui_dst.exists():
        shutil.rmtree(ui_dst)
    shutil.copytree(ROOT / "ui", ui_dst)

    # 5. LICENSE & README.md
    for fname in ("LICENSE", "README.md"):
        fp = ROOT / fname
        if fp.exists():
            shutil.copy2(fp, dist_app_dir / fname)


def _smoke_test_frozen_exe(dist_app_dir: Path) -> dict:
    exe = dist_app_dir / "KiboOrganizer.exe"
    if not exe.exists():
        raise FileNotFoundError(f"未找到打包产物: {exe}")

    tmp_out = Path(tempfile.gettempdir()) / "kibo_organizer_smoke.json"
    if tmp_out.exists():
        tmp_out.unlink()

    cmd = [str(exe), "--smoke-test", "--smoke-test-clean", "--smoke-test-out", str(tmp_out)]
    print(f"\n>>> {' '.join(cmd)}", flush=True)
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        res = subprocess.run(cmd, cwd=str(dist_app_dir), env=env, timeout=120)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740 and not os.environ.get("CI"):
            print(
                "[跳过] 当前本地终端非管理员权限，无法直接启动 requireAdministrator 冻结版 EXE（WinError 740）；"
                "如需在本地执行冻结态自检请使用管理员终端运行本脚本。",
                flush=True,
            )
            return {"ok": True, "skipped_non_admin": True}
        raise
    summary = None
    if tmp_out.exists():
        summary = json.loads(tmp_out.read_text(encoding="utf-8"))
        tmp_out.unlink(missing_ok=True)
    if res.returncode != 0 or not summary or not summary.get("ok") or not summary.get("frozen"):
        if summary and summary.get("traceback"):
            print("\n--- 冻结版自检异常堆栈 ---\n" + str(summary["traceback"]), flush=True)
        raise RuntimeError(f"冻结版自检失败 (exit={res.returncode}): {summary}")
    if Path(summary["app_dir"]).resolve() != dist_app_dir.resolve():
        raise RuntimeError(f"app_dir 解析不匹配: {summary['app_dir']} != {dist_app_dir}")
    print(f"[冒烟自检通过] {json.dumps(summary, ensure_ascii=False)}", flush=True)
    return summary


def _zip_portable_dir(dist_app_dir: Path, zip_path: Path) -> str:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(dist_app_dir.rglob("*")):
            if fp.is_file():
                arcname = Path(dist_app_dir.name) / fp.relative_to(dist_app_dir)
                zf.write(fp, arcname.as_posix())

    sha = hashlib.sha256()
    with open(zip_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(chunk)
    digest = sha.hexdigest()
    sha_path = zip_path.with_suffix(zip_path.suffix + ".sha256")
    sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    return digest


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Windows portable zip for KiboOrganizer")
    parser.add_argument("--version", default=APP_VERSION, help="Version tag (e.g. 0.2.1 or v0.2.1)")
    parser.add_argument("--skip-tests", action="store_true", help="Skip unit tests before build")
    parser.add_argument("--skip-zip", action="store_true", help="Only build dist/KiboOrganizer without zipping")
    args = parser.parse_args()

    ver = str(args.version).strip().lstrip("v")

    if not args.skip_tests:
        print("=== [1/5] 运行离线单元测试 ===")
        _run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"])

    print("=== [2/5] PyInstaller --onedir 打包 ===")
    _run([sys.executable, "-m", "PyInstaller", "KiboOrganizer.spec", "--clean", "--noconfirm"])

    dist_app_dir = ROOT / "dist" / "KiboOrganizer"
    print("=== [3/5] 铺设外置便携目录 (config/data/assets/ui) ===")
    _copy_portable_external_files(dist_app_dir)

    print("=== [4/5] 运行冻结版 EXE 无界面冒烟自检 ===")
    _smoke_test_frozen_exe(dist_app_dir)

    if not args.skip_zip:
        print("=== [5/5] 压缩绿色便携版 ZIP 与校验和 ===")
        zip_name = f"AzurPromilia-KiboOrganizer-v{ver}-win64-portable.zip"
        zip_path = ROOT / "dist" / zip_name
        digest = _zip_portable_dir(dist_app_dir, zip_path)
        mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"\n打包完成！")
        print(f"  绿色目录 : {dist_app_dir}")
        print(f"  发布压缩包: {zip_path} ({mb:.1f} MB)")
        print(f"  SHA256   : {digest}")


if __name__ == "__main__":
    main()
