{
  description = "Russian text analysis backend";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }: let
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};
  in {
    devShells.${system}.default = pkgs.mkShell {
      name = "jerkmate-dev";
      packages = [
        pkgs.python3
        pkgs.python3Packages.pip
        pkgs.python3Packages.virtualenv
        pkgs.stdenv.cc.cc.lib
        pkgs.zlib
        pkgs.sqlite
      ];

      shellHook = ''
        export LD_LIBRARY_PATH="${pkgs.stdenv.cc.cc.lib}/lib:${pkgs.zlib}/lib:$LD_LIBRARY_PATH"

        if [ ! -d .venv ]; then
          echo "[setup] Creating virtualenv..."
          python -m venv .venv
          echo "[setup] Installing Python dependencies..."
          .venv/bin/pip install --quiet -r requirements.txt
        fi

        source .venv/bin/activate

        if ! python -c "import ru_core_news_sm" 2>/dev/null && \
           ! python -c "import ru_core_news_md" 2>/dev/null && \
           ! python -c "import ru_core_news_lg" 2>/dev/null; then
          echo " [!] No spaCy Russian model found. Run the first-time setup step above."
        fi

        echo ""
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo " Russian Text Analyzer — dev environment ready"
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo ""
        echo " First-time setup (if not done yet):"
        echo "   python -m spacy download ru_core_news_lg"
        echo ""
        echo " Run the server:"
        echo "   python -m backend.main                   lg model (default, most accurate)"
        echo "   python -m backend.main --model md        medium model"
        echo "   python -m backend.main --model sm        small model (fastest)"
        echo "   python -m backend.main --port 9000       custom port"
        echo "   python -m backend.main --reload          auto-reload on code changes"
        echo ""
        echo " Then open:  http://127.0.0.1:8000"
        echo " API docs:   http://127.0.0.1:8000/docs"
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo ""
      '';
    };
  };
}
