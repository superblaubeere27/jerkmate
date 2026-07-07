{
  description = "Whisper CUDA shell for GTX 1080 (Pascal/sm_61) on NixOS";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs {
        inherit system;
        config.allowUnfree = true;
      };

      python = pkgs.python311;
      pythonWithTools = python.withPackages (ps: [
        ps.pip
        ps.setuptools
        ps.wheel
      ]);

      runtimeLibs = pkgs.lib.makeLibraryPath [
        pkgs.stdenv.cc.cc.lib
        pkgs.zlib
        pkgs.openssl
        pkgs.libffi
      ];
    in {
      devShells.${system}.default = pkgs.mkShell {
        name = "whisper-cu118";

        packages = [
          pythonWithTools
          pkgs.ffmpeg
          pkgs.git
          pkgs.wget
        ];

        shellHook = ''
          # Needed for pip wheels on NixOS (torch binary extensions)
          export LD_LIBRARY_PATH="/run/opengl-driver/lib:/run/opengl-driver-32/lib:${runtimeLibs}:$LD_LIBRARY_PATH"

          echo "--- Whisper CUDA env (GTX 1080 / sm_61) ---"
          echo "Python: $(python --version)"
          echo
          echo "1) Create venv (once):"
          echo "   python -m venv .venv"
          echo "   source .venv/bin/activate"
          echo
          echo "2) Install CUDA 11.8 PyTorch wheels (supports Pascal):"
          echo "   python -m pip install --upgrade pip"
          echo "   python -m pip install -r requirements-cu118.txt"
          echo
          echo "3) Validate CUDA:"
          echo "   python - <<'PY'"
          echo "import torch"
          echo "print(torch.__version__, torch.version.cuda)"
          echo "print('cuda available:', torch.cuda.is_available())"
          echo "print('gpu:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none')"
          echo "PY"
          echo "---------------------------------------------"
        '';
      };
    };
}
