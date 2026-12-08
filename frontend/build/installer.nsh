; Star Desk NSIS hooks (SPEC §3.2, §11.4, §19)
!macro customInstall
  ; v1.3 rename: carry the old CoworkDesktop data (settings, chats, history, models) over, once.
  IfFileExists "$APPDATA\StarDesk\*.*" +4 0
  IfFileExists "$APPDATA\CoworkDesktop\*.*" 0 +3
    DetailPrint "Moving your Cowork Desktop data to $APPDATA\StarDesk ..."
    Rename "$APPDATA\CoworkDesktop" "$APPDATA\StarDesk"

  CreateDirectory "$APPDATA\StarDesk\models"

  ; Air-gapped install: .gguf model(s) placed next to the Setup .exe (USB stick / network share),
  ; either in a "models" sub-folder or directly beside it.
  IfFileExists "$EXEDIR\models\*.gguf" 0 +3
    DetailPrint "Copying AI model(s) from $EXEDIR\models ..."
    CopyFiles "$EXEDIR\models\*.gguf" "$APPDATA\StarDesk\models"
  IfFileExists "$EXEDIR\*.gguf" 0 +3
    DetailPrint "Copying AI model(s) from $EXEDIR ..."
    CopyFiles "$EXEDIR\*.gguf" "$APPDATA\StarDesk\models"

  ; Model baked into the installer with build_windows.ps1 -BundleModel: move it to the
  ; user-writable models folder so it can be switched/removed without admin rights.
  IfFileExists "$INSTDIR\resources\models\*.gguf" 0 +4
    DetailPrint "Installing bundled AI model ..."
    CopyFiles "$INSTDIR\resources\models\*.gguf" "$APPDATA\StarDesk\models"
    RMDir /r "$INSTDIR\resources\models"
!macroend
