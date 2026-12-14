# Third-party components

The native desktop uses Python, PySide6-Essentials/Qt, Shiboken, QtAwesome, QtPy, keyring, cryptography, tzdata, pypdf (reads the text of PDFs on tickets for the Assistant) and pypdfium2 with PDFium (draws scanned PDF pages for OCR and for models that read images). The translation workbench (D-130) uses SudachiPy with sudachidict-core (Japanese words), RapidFuzz (fuzzy matches), pyahocorasick (term search), simplemma (English lemmas), charset-normalizer (encodings), lxml, openpyxl with et_xmlfile, python-docx, python-pptx with XlsxWriter, pdfminer.six and Pillow (reading and writing documents), and typing_extensions. The build uses PyInstaller and NSIS for the Windows installer. The app's generated DayFrame mark is in assets; UI glyphs come from the bundled QtAwesome sets.

Preserve dependency license notices when redistributing. The bundle includes distribution metadata/notices under _internal/*dist-info, QtAwesome's supplied font assets/notices, and the available Python license under _internal/licenses/python. Exact installed versions are recorded in requirements-windows.lock.txt.

The installer build also copies the selected NSIS compiler's unmodified COPYING notice into _internal/licenses/nsis/COPYING before creating the installer and its uninstall manifest.

Source/project references:

- [Python](https://www.python.org/)
- [Qt for Python licensing](https://doc.qt.io/qtforpython-6/licenses.html)
- [PySide source](https://code.qt.io/cgit/pyside/pyside-setup.git/)
- [Qt source](https://code.qt.io/)
- [QtAwesome and icon/font notices](https://github.com/spyder-ide/qtawesome)
- [QtPy](https://github.com/spyder-ide/qtpy)
- [keyring](https://github.com/jaraco/keyring)
- [cryptography](https://github.com/pyca/cryptography)
- [tzdata](https://github.com/python/tzdata)
- [pypdf](https://github.com/py-pdf/pypdf) (BSD-3-Clause)
- [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) (BSD-3-Clause or Apache-2.0) and [PDFium](https://pdfium.googlesource.com/pdfium/) (BSD-3-Clause and Apache-2.0, with its third-party notices in pypdfium2's distribution metadata)
- [SudachiPy](https://github.com/WorksApplications/SudachiPy) and [SudachiDict](https://github.com/WorksApplications/SudachiDict) (Apache-2.0)
- [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) (MIT)
- [pyahocorasick](https://github.com/WojciechMula/pyahocorasick) (BSD-3-Clause)
- [simplemma](https://github.com/adbar/simplemma) (MIT)
- [charset-normalizer](https://github.com/jawah/charset_normalizer) (MIT)
- [lxml](https://lxml.de/) (BSD-3-Clause, with libxml2 and libxslt under MIT)
- [openpyxl](https://foss.heptapod.net/openpyxl/openpyxl) and [et_xmlfile](https://foss.heptapod.net/openpyxl/et_xmlfile) (MIT)
- [python-docx](https://github.com/python-openxml/python-docx) and [python-pptx](https://github.com/scanny/python-pptx) (MIT); [XlsxWriter](https://github.com/jmcnamara/XlsxWriter) (BSD-2-Clause)
- [pdfminer.six](https://github.com/pdfminer/pdfminer.six) (MIT)
- [Pillow](https://python-pillow.github.io/) (MIT-CMU)
- [typing_extensions](https://github.com/python/typing_extensions) (PSF-2.0)
- [PyInstaller license and bootloader exception](https://pyinstaller.org/en/stable/license.html)
- [NSIS license notices](https://nsis.sourceforge.io/License)

Several color schemes adapt published palettes; colors were adjusted where needed for contrast. These projects are MIT-licensed, and DayFrame includes only color values, not their code or assets:

- [Nord](https://www.nordtheme.com/) by Arctic Ice Studio and Sven Greb
- [Catppuccin](https://catppuccin.com/)
- [Dracula](https://draculatheme.com/)
- [Tokyo Night](https://github.com/tokyo-night/tokyo-night-vscode-theme)
- [One Dark](https://github.com/atom/atom/tree/master/packages/one-dark-syntax) from Atom
- [Monokai](https://monokai.pro/) palette by Wimer Hazenberg
- [Gruvbox](https://github.com/morhetz/gruvbox) by Pavel Pertsev
- [Solarized](https://ethanschoonover.com/solarized/) by Ethan Schoonover
- [Rosé Pine](https://rosepinetheme.com/)
- [Everforest](https://github.com/sainnhe/everforest) by sainnhe

The Ukiyo-e theme shows public-domain woodblock prints from The Metropolitan Museum of Art's Open Access collection (released under CC0). The files in dayframe/resources/prints are the Museum's scans, cropped to the printed image and reduced in size; the app shows Misaka in grayscale for Sumi-e and dims Kanbara for the Yoru night print.

- great-wave.jpg: Katsushika Hokusai, Under the Wave off Kanagawa (The Great Wave), from Thirty-six Views of Mount Fuji, ca. 1830–32. The Met, JP1847, H. O. Havemeyer Collection, Bequest of Mrs. H. O. Havemeyer, 1929. [Object 45434](https://www.metmuseum.org/art/collection/search/45434)
- hodogaya.jpg: Katsushika Hokusai, Hodogaya on the Tōkaidō, from Thirty-six Views of Mount Fuji, ca. 1830–32. The Met, JP2562, The Howard Mansfield Collection, Purchase, Rogers Fund, 1936. [Object 57003](https://www.metmuseum.org/art/collection/search/57003)
- misaka.jpg: Katsushika Hokusai, Reflection in Lake at Misaka in Kai Province, from Thirty-six Views of Mount Fuji, ca. 1830–32. The Met, JP2969, Henry L. Phillips Collection, Bequest of Henry L. Phillips, 1939. [Object 54868](https://www.metmuseum.org/art/collection/search/54868)
- kanbara.jpg: Utagawa Hiroshige, A Snowy Evening at Kanbara Station, from The Fifty-three Stations of the Tōkaidō, ca. 1833–34. The Met, JP486, Rogers Fund, 1918. [Object 36937](https://www.metmuseum.org/art/collection/search/36937)
- red-fuji.jpg: Katsushika Hokusai, South Wind, Clear Sky (Red Fuji), from Thirty-six Views of Mount Fuji, ca. 1830–32. The Met, JP9, Rogers Fund, 1914. [Object 36490](https://www.metmuseum.org/art/collection/search/36490)

Dependencies retain their own licenses. No public project license has been selected for the owner's DayFrame source.

The translation workbench's starter library (game and business terms, phrases and patterns) is original, generic content written for LocForge by the same owner. Reference corpora are not part of the source or the package: the owner loads them into the device-only translation database, where their units keep their source as `corpus:<name>`. The two migrated from LocForge need their attribution wherever their matches are shown:

- Japanese Law Translation, under the Public Data License 1.0: "Source: Japanese Law Translation Database System (Ministry of Justice, Japan)".
- Tatoeba, under CC BY 2.0 FR: "Sentences from Tatoeba (https://tatoeba.org), CC BY 2.0 FR".

The OCR reader runs programs the owner keeps outside DayFrame and DayFrame neither bundles nor downloads: the [next-ocr](https://huggingface.co/thelamapi/next-ocr) model (Apache-2.0) and [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT).
