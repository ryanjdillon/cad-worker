# cad-worker: the headless CAD toolchain agents drive over MCP (P-DIL-53).
#
# One image, several servers: each k3s Deployment picks its server by args.
#   kicad      KiCad 10 via mixelpixx/KiCAD-MCP-Server (SWIG pcbnew backend),
#              stdio, exposed as Streamable HTTP by mcp-proxy
#   build123d  build123d-mcp in its own HTTP mode
#   skidl      cad-skidl (this repo), stdio, served by the kicad pod's
#              mcp-proxy as a named server at /servers/skidl/mcp
#   sculta     sculta-mcp, stdio, exposed as Streamable HTTP by mcp-proxy
# kicad-cli, SKiDL, build123d and fastroute are also on PATH for CI jobs that use the image
# directly.
#
# Base pinned by digest, never by tag. KiCad 10.0.8 is the same version as the
# laconchita desktop. The desktop and this image must be at least as new as the
# newest product repo, because an older KiCad cannot open a file from a newer
# one (nix-config docs/cad/README.md, "Versions"). Update this image and the
# desktop together.
# The -full variant carries the 3D models (STEP export, renders, enclosure fit).
FROM kicad/kicad:10.0.8-full@sha256:4ae56a2c3202334383ab70ad698c649d7a9e2b7ba207088b2a38eca40a2b4e84

USER root

# The servers execute agent-written code, so nothing in the image may lead back
# to root:
# - the base gives its kicad user passwordless sudo; take that away;
# - strip every setuid/setgid bit and the one file capability (gst-ptp-helper).
#   cap-drop ALL alone would not stop a setuid exec from becoming uid 0; the
#   Deployment's allowPrivilegeEscalation: false does, and this is the second
#   layer.
# The pods run as the host's cad user (uid/gid 1012, owner of /srv/cad); give it
# a passwd entry so getpwuid() callers (git, ssh, getpass) get a name.
RUN gpasswd -d kicad sudo \
 && rm -f /etc/sudoers.d/* \
 && find / -xdev -type f \( -perm -4000 -o -perm -2000 \) -exec chmod a-s {} + \
 && setcap -r /usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper \
 && groupadd --gid 1012 cad \
 && useradd --uid 1012 --gid 1012 --no-create-home --home-dir /tmp/home \
      --shell /usr/sbin/nologin cad \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      git \
      nodejs \
      npm \
      python3-venv \
      tini \
      libgl1 \
      libegl1 \
      libosmesa6 \
      libxrender1 \
      libxext6 \
 && rm -rf /var/lib/apt/lists/*

# One venv for every Python tool. --system-site-packages exposes KiCad's own
# pcbnew module (Debian's dist-packages) to it; pip never replaces pcbnew.
ENV VIRTUAL_ENV=/opt/cad
ENV PATH=/opt/cad/bin:$PATH
RUN python3 -m venv --system-site-packages /opt/cad

# KiCAD-MCP-Server, pinned to the commit behind its release tag: the tag names
# the version, the SHA makes a moved tag fail the build instead of changing
# what runs. `npm ci` checks package-lock.json integrity and runs the prepare
# script, which compiles the TypeScript; the dev dependencies are dropped after.
# patches/kicad-mcp-freerouting-cmd.patch adds FREEROUTING_CMD, so the autoroute
# tool runs fastroute instead of `java -jar freerouting.jar`. Drop it when the
# server has the same option upstream.
COPY patches /tmp/patches
ARG KICAD_MCP_VERSION=v2.8.2
ARG KICAD_MCP_COMMIT=670d2a9c48e1588f2e07edaf656b5e301fc55a50
RUN git clone --depth 1 --branch ${KICAD_MCP_VERSION} \
      https://github.com/mixelpixx/KiCAD-MCP-Server.git /opt/kicad-mcp \
 && cd /opt/kicad-mcp \
 && test "$(git rev-parse HEAD)" = "${KICAD_MCP_COMMIT}" \
 && git apply /tmp/patches/kicad-mcp-freerouting-cmd.patch \
 && npm ci \
 && npm prune --omit=dev \
 && npm cache clean --force \
 && rm -rf .git

# fastroute, a Rust port of Freerouting with the same command line, so the
# image needs no Java. Same version as the skrap dev shell; the release
# tarball is pinned by the SHA256 in the release's SHA256SUMS.txt.
ARG FASTROUTE_VERSION=0.1.14
ADD --checksum=sha256:079a109f76d84836e7d7a54519e75759dcab9baacc9c58b4224b027b852e49c6 \
    https://github.com/parisxmas/fastroute/releases/download/v${FASTROUTE_VERSION}/fastroute-${FASTROUTE_VERSION}-linux-x64.tar.gz \
    /tmp/fastroute.tar.gz
RUN tar -xzf /tmp/fastroute.tar.gz -C /tmp \
 && install -m 0755 /tmp/fastroute-${FASTROUTE_VERSION}-linux-x64/fastroute /usr/local/bin/fastroute \
 && install -d /usr/share/doc/fastroute \
 && install -m 0644 /tmp/fastroute-${FASTROUTE_VERSION}-linux-x64/LICENSE \
      /tmp/fastroute-${FASTROUTE_VERSION}-linux-x64/NOTICE /usr/share/doc/fastroute/ \
 && rm -rf /tmp/fastroute* /tmp/patches \
 && fastroute --help | head -1 | grep -qx "fastroute ${FASTROUTE_VERSION}"

# Sculta, a text-scripted CAD engine for agents (MIT), beside build123d: the
# `sculta` CLI and `sculta-mcp`, a stdio MCP server that mcp-proxy serves. The
# static musl release tarball is pinned by the SHA256 in the release's
# sculta-linux-x86_64-musl.sha256. sculta-mcp's --root limits every file it
# writes or loads to one directory; the Deployment always sets it.
ARG SCULTA_VERSION=0.6.0
ADD --checksum=sha256:60230f20dfc6f1474a45084d6529aa972d3f99ad74d78e13446e5ce0f9fa7345 \
    https://github.com/wrong-nebula/sculta/releases/download/v${SCULTA_VERSION}/sculta-linux-x86_64-musl.tar.gz \
    /tmp/sculta.tar.gz
ADD --checksum=sha256:975e156b77c19283c36cc6ba576e31269ee5d3dcb79c3a8a2eb3aec6d9512675 \
    https://raw.githubusercontent.com/wrong-nebula/sculta/v${SCULTA_VERSION}/LICENSE \
    /tmp/sculta-LICENSE
RUN mkdir /tmp/sculta \
 && tar -xzf /tmp/sculta.tar.gz -C /tmp/sculta \
 && install -m 0755 /tmp/sculta/sculta /tmp/sculta/sculta-mcp /usr/local/bin/ \
 && install -d /usr/share/doc/sculta \
 && install -m 0644 /tmp/sculta-LICENSE /usr/share/doc/sculta/LICENSE \
 && rm -rf /tmp/sculta /tmp/sculta.tar.gz /tmp/sculta-LICENSE \
 && sculta --version | grep -qx "sculta ${SCULTA_VERSION}"

# Every Python package is pinned and hash-checked: requirements.lock is compiled
# from requirements.in, which also lists KiCAD-MCP-Server's Python dependencies
# (its own requirements.txt only gives lower bounds).
COPY requirements.lock /opt/cad/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /opt/cad/requirements.lock

# mcp-proxy (stdio servers -> Streamable HTTP) gets a venv of its own: 0.12.0
# imports mcp 1.x internals, while build123d-mcp needs mcp 2.x.
COPY mcp-proxy.lock /opt/mcp-proxy.lock
RUN python3 -m venv /opt/mcp-proxy \
 && /opt/mcp-proxy/bin/pip install --no-cache-dir --require-hashes -r /opt/mcp-proxy.lock \
 && ln -s /opt/mcp-proxy/bin/mcp-proxy /usr/local/bin/mcp-proxy

# The KiCad MCP server looks for its Python here before anything else, so it
# runs inside the venv and sees both pcbnew and its own requirements.
ENV KICAD_PYTHON=/opt/cad/bin/python
ENV FREEROUTING_CMD=/usr/local/bin/fastroute

# KiCad's stock library locations. SKiDL 2.2.1 has no KiCad 10 backend; its
# KICAD9 one reads the version-10 symbol files through KICAD9_SYMBOL_DIR, and
# looks for the footprint table under ~/.config/kicad/9.0, which cad-entrypoint
# links to the 10.0 one it seeds.
ENV KICAD_SYMBOL_DIR=/usr/share/kicad/symbols \
    KICAD9_SYMBOL_DIR=/usr/share/kicad/symbols \
    KICAD10_SYMBOL_DIR=/usr/share/kicad/symbols \
    KICAD10_FOOTPRINT_DIR=/usr/share/kicad/footprints \
    KICAD10_3DMODEL_DIR=/usr/share/kicad/3dmodels

# cad-skidl: the MCP server that runs SKiDL scripts (one tool, run_skidl).
COPY cad-skidl/server.py /opt/cad-skidl/server.py
COPY cad-entrypoint /usr/local/bin/cad-entrypoint

USER 1012:1012
WORKDIR /srv/cad
ENV HOME=/tmp/home
# tini is PID 1 and reaps the processes that agent code leaves behind (a
# timed-out SKiDL run's children). mcp-proxy as PID 1 would not reap them.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/cad-entrypoint"]
CMD ["kicad-cli", "version"]
