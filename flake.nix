{
  description = "ichthyolith-db: ichthyolith catalogue service, client and record schemas";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        python = pkgs.python312;
      in {
        devShells.default = pkgs.mkShell {
          packages = [
            python
            pkgs.git
            pkgs.uv
            pkgs.stdenv.cc.cc.lib
            pkgs.zlib
          ];

          LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [
            pkgs.stdenv.cc.cc.lib
            pkgs.zlib
          ];

          # The venv is derived state: `uv sync` (re)creates it to match pyproject.toml
          # and uv.lock on every entry, and is a no-op when nothing changed.
          # Use uv, not pip, in this venv. To start clean: rm -rf .venv && nix develop
          shellHook = ''
            export UV_PYTHON=${python}/bin/python
            export UV_PYTHON_DOWNLOADS=never  # uv-downloaded interpreters break on NixOS
            uv sync --all-extras
            source .venv/bin/activate
            echo "ichthyolith-db dev shell (Python $(python --version 2>&1 | cut -d' ' -f2))"
          '';
        };
      }
    );
}
