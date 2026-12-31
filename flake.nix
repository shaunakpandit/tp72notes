{
  description = "Turn TP-7 voice notes into linked daily markdown notes";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { nixpkgs, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      packages.${system}.default = pkgs.callPackage ./nix/package.nix { };

      devShells.${system}.default = pkgs.mkShell {
        packages = [ (pkgs.python3.withPackages (python: [ python.faster-whisper ])) ];
        TP72NOTES_LIBMTP = "${pkgs.libmtp.out}/lib/libmtp.so.9";
      };

      nixosModules.default = ./nix/module.nix;
    };
}
