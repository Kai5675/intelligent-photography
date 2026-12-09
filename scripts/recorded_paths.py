"""Resolve historical project paths without modifying original experiment records."""
from pathlib import Path


def project_file(value, root):
    root = Path(root).resolve()
    text = str(value).replace('\\', '/')
    # Prefer this checkout even if the original author's directory also exists.
    for directory in ('test-results', 'lmh', 'configs', 'hk_agent', 'scripts'):
        marker = '/'+directory+'/'
        if marker in text:
            suffix = directory+'/'+text.rsplit(marker,1)[1]
            if '..' in Path(suffix).parts:
                raise ValueError('Historical path traversal is not allowed')
            return root/suffix
    path = Path(value)
    if not path.is_absolute():
        if '..' in path.parts:
            raise ValueError('Historical path traversal is not allowed')
        return root/path
    return path
