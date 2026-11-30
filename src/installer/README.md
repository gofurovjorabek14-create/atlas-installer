# src/installer/

Inno Setup 6 script of the installer. `atlas-bank-dev.iss` only `#include`s the parts below, in order.
Depends on: the stage folder (`#define Src`) and Inno Setup's `compiler:` resources.
Used by: `tools/build.py` (expands the includes and compiles).
