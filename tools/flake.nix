{
  description = "cad-tools: MCP server for the OpenSCAD, ngspice and OrcaSlicer CLIs and jlcparts lookup";

  # The same nixpkgs commit as skrap's flake.lock and nix-config's
  # `nixpkgs-cad` input (nix-config docs/cad/README.md, "Versions"), so the
  # programs here are the builds that skrap CI and the laconchita desktop
  # run. Move all three together.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/6dadaf4375be35033e1c84395adbd53ff5fded96";

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      inherit (pkgs) lib;
      python = pkgs.python3;
      openscad = pkgs.openscad-unstable;
      ngspice = pkgs.ngspice;
      orca = pkgs.orca-slicer;

      # Fonts for OpenSCAD's text(): its default font is Liberation Sans.
      # A container has no fontconfig setup of its own.
      fontsConf = pkgs.makeFontsConf {
        fontDirectories = [
          pkgs.liberation_ttf
          pkgs.dejavu_fonts
        ];
      };

      # The package versions, shown by the `versions` tool.
      nixpkgsInfo = builtins.toJSON {
        rev = nixpkgs.rev;
        openscad-unstable = openscad.version;
        ngspice = ngspice.version;
        orca-slicer = orca.version;
        mcp = python.pkgs.mcp.version;
        python = python.version;
      };

      cad-tools = python.pkgs.buildPythonApplication {
        pname = "cad-tools";
        version = "0.1.0";
        pyproject = true;
        src = lib.fileset.toSource {
          root = ./.;
          fileset = lib.fileset.unions [
            ./pyproject.toml
            ./src
            ./tests
          ];
        };
        build-system = [ python.pkgs.setuptools ];
        dependencies = [ python.pkgs.mcp ];
        # The unit tests run in the build, so `nix build` fails on a failed
        # test. They need none of the CAD programs.
        nativeCheckInputs = [
          python.pkgs.pytestCheckHook
          pkgs.util-linux
        ];
        makeWrapperArgs = [
          "--set-default"
          "CAD_TOOLS_OPENSCAD"
          "${openscad}/bin/openscad"
          "--set-default"
          "CAD_TOOLS_NGSPICE"
          "${ngspice}/bin/ngspice"
          "--set-default"
          "CAD_TOOLS_ORCA"
          "${orca}/bin/orca-slicer"
          "--set-default"
          "CAD_TOOLS_ORCA_PROFILES"
          "${orca}/share/OrcaSlicer/profiles"
          # util-linux prlimit sets RLIMIT_FSIZE and RLIMIT_CPU for each
          # program (src/cad_tools/process.py).
          "--set-default"
          "CAD_TOOLS_PRLIMIT"
          "${pkgs.util-linux.bin}/bin/prlimit"
          "--set-default"
          "CAD_TOOLS_NIXPKGS"
          nixpkgsInfo
          "--set-default"
          "FONTCONFIG_FILE"
          "${fontsConf}"
          # OpenSCAD exports PNGs through EGL. With no GPU driver (a
          # container, CI), glvnd finds no EGL vendor; point it at Mesa,
          # which renders in software. The same as skrap's openscad wrapper.
          "--set-default"
          "__EGL_VENDOR_LIBRARY_FILENAMES"
          "${pkgs.mesa}/share/glvnd/egl_vendor.d/50_mesa.json"
        ];
        meta.mainProgram = "cad-tools";
      };

      # The pods run as uid/gid 1012, the host's `cad` user (cad-worker
      # README, "Runtime contract"). A passwd entry gives getpwuid() callers
      # a name.
      etc = pkgs.runCommand "cad-tools-etc" { } ''
        mkdir -p $out/etc
        printf 'root:x:0:0:root:/root:/noshell\ncad:x:1012:1012:cad:/tmp/home:/noshell\n' >$out/etc/passwd
        printf 'root:x:0:\ncad:x:1012:\n' >$out/etc/group
      '';

      # The command at a fixed path, for the entrypoint and the Deployment's
      # exec probes: the store path changes with each build. Only this link
      # goes into /bin; the image has no /bin/sh.
      bin = pkgs.runCommand "cad-tools-bin" { } ''
        mkdir -p $out/bin
        ln -s ${lib.getExe cad-tools} $out/bin/cad-tools
      '';

      image = pkgs.dockerTools.streamLayeredImage {
        name = "cad-tools";
        tag = "dev";
        contents = [
          etc
          bin
        ];
        # /tmp for a run without a tmpfs; with a read-only root the
        # Deployment mounts a writable volume there.
        extraCommands = ''
          mkdir -m 1777 tmp
          mkdir -p data/jlcparts
        '';
        config = {
          User = "1012:1012";
          Entrypoint = [ "/bin/cad-tools" ];
          ExposedPorts."9000/tcp" = { };
          Env = [
            "HOME=/tmp/home"
            "TMPDIR=/tmp"
            "JLCPARTS_DB=/data/jlcparts/cache.sqlite3"
          ];
          Labels = {
            "org.opencontainers.image.source" = "https://github.com/ryanjdillon/cad-worker";
            "org.opencontainers.image.revision" = self.rev or self.dirtyRev or "unknown";
            "org.opencontainers.image.description" = "cad-tools MCP server (OpenSCAD, ngspice, OrcaSlicer, jlcparts)";
          };
        };
      };
    in
    {
      packages.${system} = {
        inherit cad-tools image;
        default = cad-tools;
        # The server's Python and ngspice. They are in the image, and the
        # integration test runs its client and its direct ngspice runs with
        # them (justfile, `integration`).
        inherit python ngspice;
      };

      checks.${system}.cad-tools = cad-tools;

      devShells.${system}.default = pkgs.mkShell {
        inputsFrom = [ cad-tools ];
        packages = [
          pkgs.just
          pkgs.ruff
          (python.withPackages (ps: [
            ps.mcp
            ps.pytest
          ]))
          openscad
          ngspice
          orca
        ];
      };
    };
}
