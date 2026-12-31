{ python3Packages, libmtp, git }:

python3Packages.buildPythonApplication {
  pname = "tp72notes";
  version = "0.2.0";
  pyproject = true;
  src = ../.;
  build-system = [ python3Packages.setuptools ];
  dependencies = [ python3Packages.faster-whisper ];
  makeWrapperArgs = [ "--set" "TP72NOTES_LIBMTP" "${libmtp.out}/lib/libmtp.so.9" ];
  nativeCheckInputs = [ python3Packages.unittestCheckHook git ];
  meta.mainProgram = "tp72notes";
}
