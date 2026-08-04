{
  description = "Russian text analysis backend";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }: let
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};

    # Fetch the Russian spaCy large model wheel (no pip needed)
    ruSpacyModel = pkgs.fetchurl {
      url = "https://github.com/explosion/spacy-models/releases/download/ru_core_news_lg-3.8.0/ru_core_news_lg-3.8.0-py3-none-any.whl";
      hash = "sha256-kL1YS+hncrZH4bFc3GLgnTpxgihO4j2pXhnCv3GqAYk=";
    };

    # Build the wheel into a proper Python package
    ruSpacyModelPkg = pkgs.python3.pkgs.buildPythonPackage {
      name = "ru_core_news_lg";
      src = ruSpacyModel;
      format = "wheel";
      doCheck = false;
      pythonImportsCheck = [ "ru_core_news_lg" ];
      propagatedBuildInputs = [
        pkgs.python3.pkgs.spacy
        pkgs.python3.pkgs.pymorphy3
      ];
    };

    # Self-contained Python environment – no venv, no pip downloads
    pythonEnv = pkgs.python3.withPackages (ps: [
      ps.fastapi
      ps.uvicorn
      ps.spacy
      ps.pydantic
      ruSpacyModelPkg
    ]);
  in {
    devShells.${system}.default = pkgs.mkShell {
      name = "jerkmate-dev";
      packages = [
        pythonEnv
        pkgs.stdenv.cc.cc.lib
        pkgs.zlib
        pkgs.sqlite
      ];

      shellHook = ''
        export LD_LIBRARY_PATH="${pkgs.stdenv.cc.cc.lib}/lib:${pkgs.zlib}/lib:$LD_LIBRARY_PATH"

        echo ""
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo " Russian Text Analyzer — dev environment ready"
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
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