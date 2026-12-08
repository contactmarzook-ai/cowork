; CoworkDesktop NSIS hooks (SPEC §3.2, §11.4)
!macro customInstall
  CreateDirectory "$APPDATA\CoworkDesktop\models"

  ; Air-gapped install: .gguf model(s) placed next to the Setup .exe (USB stick / network share),
  ; either in a "models" sub-folder or directly beside it.
  IfFileExists "$EXEDIR\models\*.gguf" 0 +3
    DetailPrint "Copying AI model(s) from $EXEDIR\models ..."
    CopyFiles "$EXEDIR\models\*.gguf" "$APPDATA\CoworkDesktop\models"
  IfFileExists "$EXEDIR\*.gguf" 0 +3
    DetailPrint "Copying AI model(s) from $EXEDIR ..."
    CopyFiles "$EXEDIR\*.gguf" "$APPDATA\CoworkDesktop\models"

  ; Model baked into the installer with build_windows.ps1 -BundleModel: move it to the
  ; user-writable models folder so it can be switched/removed without admin rights.
  IfFileExists "$INSTDIR\resources\models\*.gguf" 0 +4
    DetailPrint "Installing bundled AI model ..."
    CopyFiles "$INSTDIR\resources\models\*.gguf" "$APPDATA\CoworkDesktop\models"
    RMDir /r "$INSTDIR\resources\models"
!macroend
