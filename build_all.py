#!/usr/bin/env python3
"""一键打包本地 MCP 服务可执行文件（自动识别系统生成 .exe / .dmg / 可执行文件）"""
import os, platform, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IS_WIN = platform.system() == 'Windows'
IS_MAC = platform.system() == 'Darwin'
EXE = '.exe' if IS_WIN else ''


def ensure_pyinstaller():
    venv_py = HERE / ('.build-venv/Scripts/python.exe' if IS_WIN else '.build-venv/bin/python')
    if venv_py.exists():
        return str(venv_py)
    py = sys.executable
    subprocess.run([py, '-m', 'pip', 'install', 'pyinstaller', 'pycryptodome'], check=True)
    return py


def main():
    py = ensure_pyinstaller()
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(HERE / 'build' / '_pyi_cache'))
    (HERE / 'build' / '_pyi_cache').mkdir(parents=True, exist_ok=True)
    out_name = 'WeComMcpServer'
    cmd = [
        py, '-m', 'PyInstaller', '--clean', '--noconfirm', '--onefile',
        '--name', out_name, '--distpath', str(HERE / 'dist'),
        '--workpath', str(HERE / 'build' / out_name), '--specpath', str(HERE / 'build'),
        '--collect-submodules', 'Crypto', str(HERE / 'server.py')
    ]
    if IS_MAC:
        # Mac 同时生成可执行文件与 .app 以便打成 DMG
        cmd += ['--windowed', '--name', out_name] if False else []
    subprocess.run(cmd, check=True, cwd=str(HERE), env=env)
    if IS_MAC:
        # 打 DMG 包（放入无后缀可执行文件与说明）
        dmg_dir = HERE / 'dist' / 'dmg_staging'
        dmg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HERE / 'dist' / out_name, dmg_dir / out_name)
        os.chmod(dmg_dir / out_name, 0o755)
        readme = HERE / 'README.md'
        if readme.exists():
            shutil.copy2(readme, dmg_dir / '使用说明.md')
        subprocess.run(['hdiutil', 'create', '-volname', out_name, '-srcfolder', str(dmg_dir),
                        '-ov', '-format', 'UDZO', str(HERE / 'dist' / f'{out_name}-mac.dmg')], check=True)
        shutil.rmtree(dmg_dir)
        print('DMG:', HERE / 'dist' / f'{out_name}-mac.dmg')
    print('可执行文件:', HERE / 'dist' / f'{out_name}{EXE}')


if __name__ == '__main__':
    main()
