FROM crocodilestick/calibre-web-automated:v5.0.0@sha256:96b653d693a644ef3d6daae5705b363df7db859ba0cc9c486467ee0c96262dec AS upstream
FROM upstream AS wand
WORKDIR /tmp
COPY build-wand.sh ./
RUN sh build-wand.sh

FROM upstream AS python-security
# Google Drive is optional in cps/gdriveutils.py, but mandatory in the default
# dependency manifest. Its PyDrive2 pin prevents installing patched cryptography.
RUN --mount=type=bind,source=security.txt,target=/tmp/security.txt,ro \
    set -eu; export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1; \
    manifest=/app/calibre-web-automated/requirements.txt; \
    grep -Fxq 'PyDrive2>=1.3.1,<1.22.0' "$manifest"; \
    sed -i '/^PyDrive2>=/d' "$manifest"; \
    /usr/local/bin/python3 -m pip --python /lsiopy/bin/python uninstall -y PyDrive2; \
    /usr/local/bin/python3 -m pip --python /lsiopy/bin/python install \
        --no-deps --require-hashes --only-binary=:all: -r /tmp/security.txt; \
    /usr/local/bin/python3 -m pip --python /lsiopy/bin/python check; \
    /usr/local/bin/python3 -m pip uninstall -y pip; \
    /usr/local/bin/python3 -c 'import ensurepip,shutil,pathlib;shutil.rmtree(pathlib.Path(ensurepip.__file__).parent)'

FROM python-security
RUN --mount=type=bind,from=wand,source=/wand.deb,target=/tmp/wand.deb,ro \
    set -eu; export DEBIAN_FRONTEND=noninteractive; \
    apt-get update -o APT::Update::Error-Mode=any; \
    apt-get purge -y libxml2 libxslt1.1 imagemagick imagemagick-7.q16 libmagickcore-7.q16-10 libmagickwand-7.q16-10; \
    apt-get install -y --no-install-recommends /tmp/wand.deb; \
    ldconfig; \
    if dpkg-query -s libxml2 2>/dev/null | grep -q '^Status: install ok installed' || ldconfig -p | grep -F 'libxml2.so.2 '; then exit 1; fi; \
    rm -rf /var/lib/apt/lists/*; \
    /lsiopy/bin/python -c 'from wand.image import Image; from lxml import etree; import py7zr, OpenSSL, curl_cffi; assert etree.LIBXML_VERSION >= (2,11,0); assert Image(width=32, height=32).make_blob("jpeg")[:2] == b"\xff\xd8"'

# s6 links this file into /etc/ImageMagick-7 at every boot. Keep CWA's
# existing limits, then allow only cover formats and first-page PDF previews.
RUN /lsiopy/bin/python - <<'PY'
from pathlib import Path
policy = Path("/defaults/policy.xml")
original = policy.read_text()
assert original.count("</policymap>") == 1
policy.write_text(original.replace("</policymap>", """
  <policy domain="resource" name="time" value="60"/>
  <policy domain="resource" name="list-length" value="64"/>
  <policy domain="coder" rights="none" pattern="*"/>
  <policy domain="coder" rights="read|write" pattern="{JPEG,JPG,PNG,PNG8,PNG24,PNG32,WEBP,BMP,GIF,TIFF}"/>
  <policy domain="coder" rights="read" pattern="PDF"/>
</policymap>
"""))
PY

# The upstream s6 watchdog needs curl. Select only curl from Debian's own
# stable backports, retaining the trixie ABI and the normal security repos.
RUN set -eu; export DEBIAN_FRONTEND=noninteractive; \
    echo 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.pgp] http://deb.debian.org/debian trixie-backports main' > /etc/apt/sources.list.d/backports.list; \
    apt-get update -o APT::Update::Error-Mode=any; \
    apt-get install -y --no-install-recommends curl/trixie-backports libcurl4t64/trixie-backports; \
    for pkg in curl libcurl4t64; do \
      dpkg --compare-versions "$(dpkg-query -W "$pkg" | cut -f2)" ge '8.21.0'; \
    done; \
    apt-get purge -y xdg-utils mount; \
    rm -rf /var/lib/apt/lists/* /etc/apt/sources.list.d/backports.list; \
    curl --version
