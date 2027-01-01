"""Convert JSON files to TOON.

For each .json in input/, writes a .toon file with the same data to output/.
"""

from pathlib import Path

import toon_format

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from json_input import read_json


# convert a json file to toon text
# handles conversion logic
def json_to_toon(json_file):
    """Read a JSON file and return the same data as TOON text"""
    data, _ = read_json(json_file)
    return toon_format.dumps(data) + '\n'


def _write_toon(source: Path, dest: Path) -> None:
    dest.write_text(json_to_toon(source), encoding='utf-8')


# convert all json files to toon files
# handles file system operations
def convert_json_to_toon(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all JSON files in the input folder to TOON files in the output folder.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_files(
        input_dir, output_dir, ('.json',), ('.toon',), _write_toon, target_label="TOON"
    )


if __name__ == "__main__":
    result = convert_json_to_toon()
    if not result.startswith("Converted"):
        print(result)
