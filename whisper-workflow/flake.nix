{
  description = "Torch with cuda";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs, llama-cpp }: 
  let
    system = "x86_64-linux";
    pkgs = import nixpkgs {
      inherit system;
      config = {
        allowUnfree = true;
        cudaSupport = true;
        cudaCapabilities = [ "6.1" ]; 
        cudaEnableForwardCompat = false;
      };
      overlays = [ llama-cpp.overlays.default ];
    };
  in {
  devShells.${system}.default = pkgs.mkShell {
        name = "torch-1080";

        buildInputs = [
          # Useful tools for monitoring your 1080 while running models
          pkgs.nvtopPackages.nvidia
          pkgs.cudatoolkit
          pkgs.python3Packages.torch
          pkgs.python3Packages.torchcodec
          pkgs.python3Packages.transformers
          pkgs.ffmpeg
        ];

        shellHook = ''
          echo "--- Torch GPU Environment (GTX 1080 / sm_61) ---"
          echo "GPU Monitoring:   nvtop"
          echo "----------------------------------------------------"
        '';
      };};
}

