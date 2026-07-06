{
  description = "DeepPavlov environment with CUDA support on NixOS";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachSystem [ "x86_64-linux" ] (system:
      let
        pkgs = import nixpkgs { inherit system; };
      in
      {
        devShells.default = pkgs.mkShell {
          name = "deeppavlov";

          buildInputs = with pkgs; [
            # Python 3.11 — DeepPavlov 1.7 needs numpy<1.24 (Python 3.13 incompatible)
            python311

            # Python packaging tools
            python311Packages.pip
            python311Packages.virtualenv
            python311Packages.setuptools
            python311Packages.wheel

            # NixOS GL / CUDA driver libraries
            linuxPackages.nvidia_x11_legacy580
          ];

          shellHook = ''
            # ── 1. Project root ──────────────────────────────────────
            DEEPPAVLOV_ROOT="$PWD"
            VENV_DIR="$DEEPPAVLOV_ROOT/.venv"

            # ── 2. CUDA & OpenGL driver library paths ────────────────
            setup_cuda_paths() {
              local v="$1"
              local nvidia_libs=""
              if [ -d "$v/lib/python3.11/site-packages/nvidia" ]; then
                nvidia_libs=$(find "$v/lib/python3.11/site-packages/nvidia" -name lib -type d | tr '\n' ':')
              fi
              export LD_LIBRARY_PATH="/run/opengl-driver/lib:''${nvidia_libs}''$LD_LIBRARY_PATH"
            }
            setup_cuda_paths "$VENV_DIR"

            # ── 3. NixOS Python path cleanup ─────────────────────────
            unset PYTHONPATH

            # ── 4. Helper functions ──────────────────────────────────
            activate_dp() {
              source "$VENV_DIR/bin/activate"
              unset PYTHONPATH
              setup_cuda_paths "$VENV_DIR"
              local ok
              ok=$(python3 -c 'import torch; print(torch.cuda.is_available())' 2>/dev/null || echo "no torch")
              echo "✓ DeepPavlov venv active  |  CUDA: $ok"
            }

            setup_dp() {
              echo "── Setting up DeepPavlov venv ───"

              if [ -d "$VENV_DIR" ]; then
                echo "Removing existing .venv ..."
                rm -rf "$VENV_DIR"
              fi

              echo "Creating virtualenv with Python 3.11 ..."
              virtualenv \
                --python "${pkgs.python311}/bin/python3.11" \
                --no-pip \
                --no-setuptools \
                "$VENV_DIR"

              # Install pip / setuptools inside the clean venv
              "$VENV_DIR/bin/python3" -m ensurepip --upgrade
              "$VENV_DIR/bin/pip" install --upgrade pip setuptools wheel

              echo "Installing deeppavlov ..."
              "$VENV_DIR/bin/pip" install deeppavlov

              echo ""
              echo "✓ Setup complete."
              echo "  Run:  activate_dp"
            }

            echo ""
            echo "╔════════════════════════════════════════════════════╗"
            echo "║  DeepPavlov dev environment                       ║"
            echo "╠════════════════════════════════════════════════════╣"
            echo "║  Commands:                                        ║"
            echo "║    setup_dp     — create/refresh .venv (1st time) ║"
            echo "║    activate_dp  — activate .venv + CUDA paths     ║"
            echo "╚════════════════════════════════════════════════════╝"
            echo ""
          '';
        };
      });
}