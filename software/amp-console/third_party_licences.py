"""Write the licences of everything the built app carries into one file.

Run by the build scripts, with the Python that builds the app:
    python third_party_licences.py THIRD-PARTY-LICENCES.txt
"""
from importlib import metadata
from pathlib import Path
import re
import sys
import sysconfig

HERE = Path(__file__).resolve().parent
LICENCE = re.compile(r'(licen[cs]e|copying|notice|copyright|authors)', re.I)
NOT_SHIPPED = {'pip', 'setuptools', 'wheel'}


def installed(names):
    """The named packages and everything they need here, without the build-only ones."""
    found, waiting = {}, list(names)
    while waiting:
        name = re.sub(r'[-_.]+', '-', waiting.pop()).lower()
        if name in found or name in NOT_SHIPPED:
            continue
        try:
            package = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # for another system
        found[name] = package
        for need in package.requires or []:
            if 'extra ==' not in need:
                waiting.append(re.match(r'[\w.-]+', need)[0])
    return [found[name] for name in sorted(found)]


def python_licence():
    for folder in (sys.base_prefix, sysconfig.get_path('stdlib'), Path(sysconfig.get_path('stdlib')).parent):
        for name in ('LICENSE.txt', 'LICENSE'):
            if (Path(folder) / name).is_file():
                return (Path(folder) / name).read_text(encoding='utf-8', errors='replace')
    raise SystemExit('The Python licence was not found.')


def collect():
    lines = (HERE / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    names = [re.match(r'[\w.-]+', line)[0] for line in lines if line.strip() and line[0] != '#']
    parts = ['Amp Console carries the open-source software below. Each part keeps its own licence.\n']
    parts.append(f'{"=" * 78}\nPython {sys.version.split()[0]}\n{"=" * 78}\n' + python_licence())
    missing = []
    for package in installed(names):
        info = package.metadata
        parts.append(f'{"=" * 78}\n{info["Name"]} {package.version}\n'
                     f'{info.get("License-Expression") or (info.get("License") or "").splitlines()[:1] or ""}\n'
                     f'{info.get("Home-page") or ""}\n{"=" * 78}')
        texts = [f for f in package.files or [] if LICENCE.search(f.name) and f.suffix not in ('.py', '.pyc')]
        for item in texts:
            parts.append(item.locate().read_text(encoding='utf-8', errors='replace'))
        if not texts:
            missing.append(info['Name'])
            parts.append('This package ships no licence file. See its home page for the text.')
    # Libraries inside those packages, and packages that ship no licence file.
    for item in sorted((HERE / 'licences').glob('*.txt')):
        parts.append(f'{"=" * 78}\n{item.stem}\n{"=" * 78}\n' + item.read_text(encoding='utf-8', errors='replace'))
    return '\n'.join(parts), missing


if __name__ == '__main__':
    text, without = collect()
    Path(sys.argv[1]).write_text(text, encoding='utf-8')
    print('Licences written.', 'No licence file in: ' + ', '.join(without) if without else '')
