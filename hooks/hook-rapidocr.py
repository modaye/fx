"""PyInstaller：RapidOCR 的 onnx 模型在包装内，需要随包收集。"""

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("rapidocr")
hiddenimports = collect_submodules("rapidocr")
