#!/usr/bin/env python3
"""
Convert results.json file to CSV file

Usage:
#ensure you have file results.json in same directory
#run the following command.
python3 convert_to_csv.py


"""

import json
import csv

# Read the JSON file
with open('results.json', 'r') as f:
    data = json.load(f)

items = data.get('items', [])

# Open CSV file for writing
with open('results.csv', 'w', newline='', encoding='utf-8') as csvfile:
    if not items:
        print("No items found in JSON file")
        exit(1)

    # Get all unique keys from all items (flattened)
    fieldnames = set()
    for item in items:
        for key in item.keys():
            if key == 'alertStatus':
                # Flatten alertStatus
                for alert_key in item[key].keys():
                    fieldnames.add(f'alertStatus_{alert_key}')
            elif key in ['appNames', 'scannedPolicies']:
                # Keep arrays as JSON strings
                fieldnames.add(key)
            else:
                fieldnames.add(key)

    fieldnames = sorted(list(fieldnames))

    writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
    writer.writeheader()

    # Write rows
    for item in items:
        row = {}
        for key, value in item.items():
            if key == 'alertStatus':
                # Flatten alertStatus
                for alert_key, alert_value in value.items():
                    row[f'alertStatus_{alert_key}'] = alert_value
            elif key in ['appNames', 'scannedPolicies']:
                # Convert arrays to JSON strings
                row[key] = json.dumps(value)
            else:
                row[key] = value

        writer.writerow(row)

print(f"Successfully converted {len(items)} items to results.csv")
