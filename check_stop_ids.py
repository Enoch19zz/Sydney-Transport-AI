import csv
from io import TextIOWrapper
from zipfile import ZipFile


def main():
    seen_ids = set()
    parent_ids = set()
    location_types_by_id = {}
    blank_count = 0
    duplicate_count = 0
    row_count = 0

    with ZipFile("/tmp/sydneytrains-gtfs.zip") as archive:
        with archive.open("stops.txt") as raw_stops:
            with TextIOWrapper(raw_stops, encoding="utf-8-sig", newline="") as stops:
                rows = csv.DictReader(stops)
                required_columns = {"stop_id", "parent_station", "location_type"}
                missing_columns = required_columns.difference(rows.fieldnames or [])
                if missing_columns:
                    raise SystemExit(
                        f"stops.txt is missing columns: {', '.join(sorted(missing_columns))}"
                    )

                for row in rows:
                    row_count += 1
                    stop_id = row["stop_id"]
                    parent_id = (row["parent_station"] or "").strip()
                    if parent_id:
                        parent_ids.add(parent_id)
                    if stop_id is None or not stop_id.strip():
                        blank_count += 1
                    elif stop_id in seen_ids:
                        duplicate_count += 1
                    else:
                        seen_ids.add(stop_id)
                        location_types_by_id[stop_id] = row["location_type"]

    print(f"Stop rows: {row_count}")
    print(f"Blank stop IDs: {blank_count}")
    print(f"Duplicate stop ID rows: {duplicate_count}")
    missing_parent_ids = parent_ids - seen_ids
    print(f"Distinct parent IDs missing from stop_id: {len(missing_parent_ids)}")
    non_station_parent_ids = {
        parent_id
        for parent_id in parent_ids & seen_ids
        if location_types_by_id[parent_id] != "1"
    }
    print(f"Distinct parent IDs with non-station location type: {len(non_station_parent_ids)}")


if __name__ == "__main__":
    main()
