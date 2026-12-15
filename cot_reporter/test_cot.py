from cot import get_cot_data, filter_cot_data, get_assets

raw = get_cot_data("2010-12-30", "WHEAT", data_dir="data/stage")
summary = filter_cot_data(raw)
print(summary)
# assets = get_assets("path/to/files", year=2010)