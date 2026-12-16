# Fixed P0 offline image. Build once from the repository root:
#   docker build -t cater-agent-v2:p0 docker/agent-v2
# Runtime always uses that tag with --pull=never. Do not retag a floating tag.
FROM python:3.12.12-alpine3.23@sha256:2d91681153dd4b8cdb52d4fd34a17b9edbafa4dd3086143cfd4b6c3a84c1acb0

LABEL org.opencontainers.image.title="cater-agent-v2" \
      org.opencontainers.image.description="P0 offline Python sandbox with openpyxl 3.1.5"

# openpyxl is pure Python. No compiler and no runtime installer left behind.
RUN python -m pip install --no-cache-dir --disable-pip-version-check "openpyxl==3.1.5" "et_xmlfile==2.0.0" \
 && python -c "import pathlib,shutil; root=pathlib.Path('/usr/local/lib/python3.12/site-packages'); paths=[p for name in ('pip','setuptools','wheel') for p in root.glob(name+'*')]; [shutil.rmtree(p) if p.is_dir() else p.unlink() for p in paths]; [p.unlink() for p in pathlib.Path('/usr/local/bin').glob('pip*')]; shutil.rmtree('/root/.cache', ignore_errors=True)"

RUN mkdir -p /input /candidate /work \
    && chown nobody:nobody /work \
    && chmod 755 /input /candidate /work

USER nobody
WORKDIR /work
