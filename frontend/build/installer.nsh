; Creates the user-writable models folder (SPEC §3.2) during install.
!macro customInstall
  CreateDirectory "$APPDATA\CoworkDesktop\models"
!macroend
