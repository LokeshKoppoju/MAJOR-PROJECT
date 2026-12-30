"""Create non-reused ParkFlow secrets for a new local install without printing them."""
from argparse import ArgumentParser
from pathlib import Path
import os
import secrets

from scripts.config_check import KEYS

ROOT = Path(__file__).resolve().parents[1]


def write_config(destination, template=ROOT / '.env.example'):
    values = {key: secrets.token_urlsafe(48) for key in KEYS}
    lines = template.read_text(encoding='utf-8').splitlines()
    counts = {key: 0 for key in KEYS}
    for i, line in enumerate(lines):
        key, sep, _ = line.partition('=')
        if sep and key in values:
            counts[key] += 1
            lines[i] = key + '=' + values[key]
    if any(n != 1 for n in counts.values()):
        raise ValueError('The template must define each required service secret once.')
    destination = Path(destination)
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write('\n'.join(lines)+'\n')
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / '.env')
    args = parser.parse_args()
    try:
        write_config(args.output)
    except FileExistsError:
        parser.exit(2, 'Configuration already exists; it was not changed.\n')
    print('Created local configuration with unique service secrets. No values were printed.')
