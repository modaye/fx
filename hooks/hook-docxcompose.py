from PyInstaller.utils.hooks import collect_data_files

# 包含 docxcompose 中所有数据文件（包括 templates）
datas = collect_data_files('docxcompose')
