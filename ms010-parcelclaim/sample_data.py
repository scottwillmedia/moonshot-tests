"""Generate the realistic peak-season December 2026 sample invoice CSV (FedEx + UPS)."""
import csv
import io

HEADERS = ["Carrier", "Invoice Number", "Invoice Date", "Tracking Number", "Service Type", "Shipment Date",
           "Committed Delivery Date", "Committed Delivery Time", "Actual Delivery Date", "Actual Delivery Time",
           "Transportation Charge Amount", "Net Charge Amount", "Shipment Status", "Address Type",
           "Tracking ID Charge Description", "Tracking ID Charge Amount",
           "Tracking ID Charge Description", "Tracking ID Charge Amount",
           "Recipient City", "Recipient State"]

# carrier, invoice, inv_date, tracking, service, ship, cdate, ctime, adate, atime, transport, net, status, addr,
# d1, a1, d2, a2, city, state
ROWS = [
    # Late FedEx Priority Overnight after the holiday-adjusted 12:00 commitment -> claimable
    ["FedEx", "2-901-44512", "12/17/2026", "776123450011", "FedEx Priority Overnight", "12/16/2026", "12/17/2026", "10:30", "12/17/2026", "13:12", "41.85", "52.30", "Delivered", "Commercial", "Fuel Surcharge", "7.95", "Peak Surcharge", "2.50", "Seattle", "WA"],
    # Printed commitment missed, but inside the 90-minute holiday extension -> on time, not claimable
    ["FedEx", "2-901-44512", "12/17/2026", "776123450022", "FedEx Priority Overnight", "12/16/2026", "12/17/2026", "10:30", "12/17/2026", "11:42", "38.20", "47.10", "Delivered", "Commercial", "Fuel Surcharge", "6.90", "", "", "Portland", "OR"],
    # FedEx Standard Overnight is not on the holiday extension list -> late
    ["FedEx", "2-901-44512", "12/17/2026", "776123450033", "FedEx Standard Overnight", "12/16/2026", "12/17/2026", "15:00", "12/17/2026", "16:25", "33.40", "41.05", "Delivered", "Residential", "Fuel Surcharge", "6.10", "Residential Delivery", "5.55", "Boise", "ID"],
    # FedEx First Overnight: 08:00 -> holiday 09:30; delivered 09:18 -> on time
    ["FedEx", "2-901-44512", "12/17/2026", "776123450044", "FedEx First Overnight", "12/16/2026", "12/17/2026", "08:00", "12/17/2026", "09:18", "78.60", "95.40", "Delivered", "Commercial", "Fuel Surcharge", "14.30", "", "", "Denver", "CO"],
    # Late FedEx 2Day A.M., invoiced 12/02 -> window closed 12/17 -> expired
    ["FedEx", "2-899-10233", "12/02/2026", "776123450055", "FedEx 2Day A.M.", "12/01/2026", "12/03/2026", "10:30", "12/03/2026", "14:05", "27.90", "34.60", "Delivered", "Commercial", "Fuel Surcharge", "5.20", "", "", "Phoenix", "AZ"],
    # Late FedEx Ground -> guarantee suspended
    ["FedEx", "2-901-44512", "12/17/2026", "776123450066", "FedEx Ground", "12/10/2026", "12/15/2026", "", "12/17/2026", "14:20", "14.75", "18.90", "Delivered", "Residential", "Fuel Surcharge", "2.80", "Residential Delivery", "5.55", "Spokane", "WA"],
    # Late FedEx Home Delivery -> suspended
    ["FedEx", "2-901-44512", "12/17/2026", "776123450077", "FedEx Home Delivery", "12/11/2026", "12/16/2026", "", "12/18/2026", "18:02", "16.10", "22.40", "Delivered", "Residential", "Fuel Surcharge", "3.05", "Residential Delivery", "5.55", "Tacoma", "WA"],
    # Duplicate billed tracking number (same invoice twice)
    ["FedEx", "2-901-44512", "12/17/2026", "776123450088", "FedEx Priority Overnight", "12/15/2026", "12/16/2026", "10:30", "12/16/2026", "10:05", "45.10", "56.75", "Delivered", "Commercial", "Fuel Surcharge", "8.40", "Peak Surcharge", "2.50", "Chicago", "IL"],
    ["FedEx", "2-901-44512", "12/17/2026", "776123450088", "FedEx Priority Overnight", "12/15/2026", "12/16/2026", "10:30", "12/16/2026", "10:05", "45.10", "56.75", "Delivered", "Commercial", "Fuel Surcharge", "8.40", "Peak Surcharge", "2.50", "Chicago", "IL"],
    # Voided but billed
    ["FedEx", "2-901-44512", "12/17/2026", "776123450099", "FedEx Priority Overnight", "12/15/2026", "", "", "", "", "39.95", "49.60", "Voided", "Commercial", "Fuel Surcharge", "7.15", "", "", "Austin", "TX"],
    # Residential surcharge on a commercial address
    ["FedEx", "2-901-44512", "12/17/2026", "776123450110", "FedEx Standard Overnight", "12/16/2026", "12/17/2026", "15:00", "12/17/2026", "13:40", "31.25", "44.30", "Delivered", "Commercial", "Fuel Surcharge", "5.70", "Residential Delivery", "5.55", "Dallas", "TX"],
    # Address correction (review)
    ["FedEx", "2-901-44512", "12/17/2026", "776123450121", "FedEx Ground", "12/14/2026", "12/18/2026", "", "12/18/2026", "12:10", "13.60", "36.20", "Delivered", "Residential", "Address Correction", "22.50", "", "", "Reno", "NV"],
    # Late FedEx Priority Overnight, invoice 12/05 -> deadline 12/20 -> 1 day left (urgent)
    ["FedEx", "2-900-77310", "12/05/2026", "776123450132", "FedEx Priority Overnight", "12/04/2026", "12/07/2026", "10:30", "12/07/2026", "15:48", "44.30", "55.15", "Delivered", "Commercial", "Fuel Surcharge", "8.10", "Peak Surcharge", "2.50", "Atlanta", "GA"],
    # On-time FedEx
    ["FedEx", "2-901-44512", "12/17/2026", "776123450143", "FedEx Priority Overnight", "12/16/2026", "12/17/2026", "10:30", "12/17/2026", "09:52", "36.70", "45.30", "Delivered", "Commercial", "Fuel Surcharge", "6.60", "", "", "Salt Lake City", "UT"],
    # UPS Next Day Air late -> claimable (UPS window from scheduled delivery 12/16 -> 12/31)
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA10123456701", "UPS Next Day Air", "12/15/2026", "12/16/2026", "10:30", "12/16/2026", "14:36", "48.90", "61.20", "Delivered", "Commercial", "Fuel Surcharge", "9.30", "Peak Surcharge", "3.00", "Los Angeles", "CA"],
    # UPS Next Day Air Saver delivered evening -> on time (guaranteed to 11:59 p.m.)
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA10123456702", "UPS Next Day Air Saver", "12/15/2026", "12/16/2026", "15:00", "12/16/2026", "19:45", "40.15", "50.80", "Delivered", "Residential", "Fuel Surcharge", "7.60", "Residential Surcharge", "6.50", "San Diego", "CA"],
    # UPS Ground late -> not covered
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA10323456703", "UPS Ground", "12/09/2026", "12/14/2026", "", "12/16/2026", "15:10", "15.30", "19.85", "Delivered", "Residential", "Fuel Surcharge", "2.90", "Residential Surcharge", "6.50", "Sacramento", "CA"],
    # UPS 2nd Day Air late -> suspended
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA10223456704", "UPS 2nd Day Air", "12/14/2026", "12/16/2026", "", "12/17/2026", "13:00", "24.60", "30.75", "Delivered", "Commercial", "Fuel Surcharge", "4.65", "", "", "Las Vegas", "NV"],
    # UPS Next Day Air late, scheduled 12/02 -> deadline 12/17 -> expired
    ["UPS", "0000A1B2C325", "12/04/2026", "1Z999AA10123456705", "UPS Next Day Air", "12/01/2026", "12/02/2026", "10:30", "12/03/2026", "09:15", "52.40", "65.10", "Delivered", "Commercial", "Fuel Surcharge", "9.80", "", "", "New York", "NY"],
    # UPS duplicate billed on two invoices
    ["UPS", "0000A1B2C325", "12/04/2026", "1Z999AA10123456706", "UPS Next Day Air", "12/02/2026", "12/03/2026", "10:30", "12/03/2026", "09:40", "46.20", "57.30", "Delivered", "Commercial", "Fuel Surcharge", "8.70", "", "", "Boston", "MA"],
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA10123456706", "UPS Next Day Air", "12/02/2026", "12/03/2026", "10:30", "12/03/2026", "09:40", "46.20", "57.30", "Delivered", "Commercial", "Fuel Surcharge", "8.70", "", "", "Boston", "MA"],
    # UPS 2nd Day Air A.M. late -> claimable
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA11223456707", "UPS 2nd Day Air A.M.", "12/14/2026", "12/16/2026", "10:30", "12/16/2026", "13:25", "35.80", "44.10", "Delivered", "Commercial", "Fuel Surcharge", "6.80", "", "", "Minneapolis", "MN"],
    # UPS void label billed
    ["UPS", "0000A1B2C326", "12/18/2026", "1Z999AA10323456708", "UPS Ground", "12/15/2026", "", "", "", "", "12.40", "15.95", "Void", "Commercial", "Fuel Surcharge", "2.35", "", "", "Omaha", "NE"],
]


def sample_csv_bytes() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADERS)
    w.writerows(ROWS)
    return buf.getvalue().encode("utf-8")


if __name__ == "__main__":
    import os
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples", "sample_peak_dec_2026.csv")
    with open(out, "wb") as fh:
        fh.write(sample_csv_bytes())
    print(out)

