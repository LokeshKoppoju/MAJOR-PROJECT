"""Shared settings for optional, authenticated planning-only model transports."""

from dataclasses import dataclass, field
import re
from urllib.parse import urlsplit

LIVE_MODES = frozenset({'local', 'kaggle', 'kaggle_ssh'})
_LOCAL_URL = re.compile(r'http://(?:127[.]0[.]0[.]1|\[::1\]):[1-9][0-9]{0,4}/v1')
_DEFAULT_LOCAL_URL = 'http://127.0.0.1:8080/v1'
_DEFAULT_MODEL = 'gemma-4-e4b-it'


class ModelTimeoutConfigError(ValueError):
    """The configured model timeout is outside the supported bounds."""


@dataclass(frozen=True)
class ModelConfig:
    url: str
    key: str = field(repr=False)
    model: str
    timeout: float
    allow_remote: bool


def lara_planning_timeout(environ):
    """Total budget for one Lara planning decision: queue, connect, generation and parsing."""
    try:
        value = float(environ.get('LARA_PLANNING_TIMEOUT_SECONDS', '') or '45')
        if not 5 <= value <= 120:
            raise ValueError
    except ValueError:
        raise ModelTimeoutConfigError('LARA_PLANNING_TIMEOUT_SECONDS must be between 5 and 120') from None
    return value


def live_model_config(environ, mode):
    """Validate configuration without making a request or echoing secret values."""
    if mode not in LIVE_MODES:
        raise ValueError('Select local, kaggle or kaggle_ssh; deterministic_test is not a real inference test')
    url = environ.get('GEMMA_BASE_URL', _DEFAULT_LOCAL_URL if mode == 'local' else '').rstrip('/')
    key = environ.get('GEMMA_API_KEY', '')
    model = environ.get('GEMMA_MODEL', _DEFAULT_MODEL)
    try:
        if any(c.isspace() or not c.isprintable() for c in url) or any(c in url for c in ('?', '#', '\\', '@')):
            raise ValueError
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError('Malformed model base URL') from None
    if mode == 'local':
        if not _LOCAL_URL.fullmatch(url) or port is None or not 1 <= port <= 65535:
            raise ValueError('Local Gemma needs HTTP on a literal loopback IP, explicit port, and /v1')
    elif mode == 'kaggle_ssh':
        if url != 'http://127.0.0.1:18081/v1':
            raise ValueError('Kaggle SSH model bridge must use Windows loopback port 18081')
    elif parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or port == 0:
        raise ValueError('Kaggle model bridge needs an authenticated HTTPS URL')
    if len(key) < 32 or any(not 33 <= ord(c) <= 126 for c in key) or key.startswith('replace-'):
        raise ValueError('Missing or weak model API key')
    if not model or len(model) > 128 or any(c.isspace() or not c.isprintable() for c in model):
        raise ValueError('Invalid model ID')
    try:
        timeout = float(environ.get('GEMMA_TIMEOUT_SECONDS', '90'))
        if not 1 <= timeout <= 120:
            raise ValueError
    except ValueError:
        raise ModelTimeoutConfigError('GEMMA_TIMEOUT_SECONDS (timeout_seconds) must be between 1 and 120') from None
    lara_planning_timeout(environ)  # fail configuration checks early
    return ModelConfig(url, key, model, timeout, mode == 'kaggle')
