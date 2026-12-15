# Build the native desktop with: python -m PyInstaller DayFrame.spec --noconfirm
from PyInstaller.utils.hooks import collect_data_files,copy_metadata
from pathlib import Path
import sys
import os
if sys.platform=="win32":
    # Exclude unrelated developer tools from DLL discovery. Qt uses Windows ICU;
    # a Poppler/Conda ICU with the same filename exports incompatible symbols.
    system=Path(os.environ["WINDIR"])
    os.environ["PATH"]=os.pathsep.join(str(p) for p in (Path(sys.executable).parent,Path(sys.base_prefix),system/"System32",system))
datas=collect_data_files("qtawesome")+collect_data_files("tzdata")
# PDFium for drawing scanned PDF pages: its DLL and the version data pypdfium2 reads at import.
datas+=collect_data_files("pypdfium2_raw",include_py_files=False)+collect_data_files("pypdfium2")
# The translation workbench (D-130): Sudachi's dictionary, the English lemmas, Office templates and PDF maps.
for package in ("sudachipy","sudachidict_core","simplemma","docx","pptx","pdfminer"):
    datas+=collect_data_files(package)
for distribution in ("PySide6-Essentials","shiboken6","QtAwesome","QtPy","keyring","cryptography","tzdata","pypdf","pypdfium2",
                     "SudachiPy","sudachidict-core","RapidFuzz","pyahocorasick","simplemma","charset-normalizer","lxml",
                     "openpyxl","et_xmlfile","python-docx","python-pptx","pdfminer.six","pillow","XlsxWriter","typing_extensions"):
    datas+=copy_metadata(distribution)
python_license=Path(sys.base_prefix)/"LICENSE.txt"
if python_license.exists():datas.append((str(python_license),"licenses/python"))
datas.append(("docs/operations/THIRD_PARTY.md","licenses"))
datas += [(str(p),"dayframe/resources") for p in Path("dayframe/resources").iterdir() if p.suffix in (".svg", ".png")]
# Public-domain woodblock prints shown behind the pages by the Ukiyo-e theme.
datas += [(str(p),"dayframe/resources/prints") for p in Path("dayframe/resources/prints").glob("*.jpg")]
# The local AI's built-in skills (D-129): each skill's SKILL.md and its reference files.
datas += [(str(p),p.parent.as_posix()) for p in Path("dayframe/resources/skills").rglob("*") if p.is_file()]
datas += [("dayframe/data/schema.sql","dayframe/data"),("dayframe/data/schema_definitions.json","dayframe/data")]
datas += [("dayframe/translate/schema.sql","dayframe/translate")]
datas += [(str(p),"dayframe/translate/starter/data") for p in Path("dayframe/translate/starter/data").glob("*.tsv")]
a=Analysis(["app.py"],pathex=[],binaries=[],datas=datas,
           hiddenimports=["keyring.backends.Windows","keyring.backends.SecretService","PySide6.QtSvg"],
           excludes=["PySide6.QtWebEngineCore","PySide6.QtWebEngineWidgets","PySide6.QtQml","PySide6.QtQuick"],
           noarchive=False)
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name="DayFrame",debug=False,
        bootloader_ignore_signals=False,strip=False,upx=False,console=False,icon="assets/DayFrame.ico")
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name="DayFrame")
