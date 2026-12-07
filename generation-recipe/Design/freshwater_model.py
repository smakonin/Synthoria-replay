"""One-minute water accounting for Synthoria. Volumes entering minute() are litres."""

import csv
from decimal import Decimal
from math import isfinite
from pathlib import Path

from Sawmill.river_intake import pump_minute


DESIGN = Path(__file__).resolve().parent
CCID = "Community surface water"
PRIVATE = "Private surface diversion"


def nonnegative(value, field):
    if not isfinite(value) or value < 0:
        raise ValueError(f"{field} must be finite and nonnegative")
    return value


def irrigation_litres(area_m2, applied_mm):
    """Gross applied depth on the watered area of one parcel."""
    return nonnegative(area_m2, "area_m2") * nonnegative(applied_mm, "applied_mm")


class WaterNetwork:
    def __init__(self, homes, parcels, fees):
        self.homes = homes
        self.parcels = parcels
        self.fees = fees

    @classmethod
    def from_workbook(cls, path=DESIGN / "Synthoria Home Inputs.xlsx",
                      tariff=DESIGN / "ccid-water-rates.csv"):
        from openpyxl import load_workbook

        homes, parcels = {}, {}
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            rows = book["Home Inputs"].iter_rows(min_row=7, values_only=True)
            headers = next(rows)
            for values in rows:
                row = dict(zip(headers, values))
                home = row["Synthoria home ID"]
                if home is None:
                    continue
                parcel, source = row["Parcel ID"], row["Water supply"]
                if not parcel or home in homes or source not in (CCID, PRIVATE):
                    raise ValueError(f"Invalid or duplicate water service for {home}")
                if parcels.setdefault(parcel, source) != source:
                    raise ValueError(f"Inconsistent water supply on shared parcel {parcel}")
                homes[home] = source
        finally:
            book.close()
        with open(tariff, encoding="utf-8-sig", newline="") as handle:
            fees = {int(row["year"]): Decimal(row["annual_household_cad"])
                    for row in csv.DictReader(handle)}
        return cls(homes, parcels, fees)

    def annual_fee(self, home_id, year):
        """CAD per occupied design account for one full year."""
        rate = self.fees[year]
        return rate if self.homes[home_id] == CCID else Decimal("0.00")

    def minute(self, domestic_l, irrigation_l, *, mill_river_l=0.0, prior_meter_m3=0.0,
               mill_head_m=None, mill_efficiency=None, district_loss_fraction=0.0, grasshoppers_water_l=0.0):
        """Balance one minute. Supply the previous end reading to continue the mill meter."""
        if not 0 <= district_loss_fraction < 1:
            raise ValueError("district_loss_fraction must be in [0, 1)")
        domestic = {CCID: 0.0, PRIVATE: 0.0}
        irrigation = {CCID: 0.0, PRIVATE: 0.0}
        for home, litres in domestic_l.items():
            domestic[self.homes[home]] += nonnegative(litres, home)
        for parcel, litres in irrigation_l.items():
            irrigation[self.parcels[parcel]] += nonnegative(litres, parcel)
        commercial = nonnegative(grasshoppers_water_l, "grasshoppers_water_l")
        delivered = domestic[CCID] + irrigation[CCID] + commercial
        district_intake = delivered / (1 - district_loss_fraction)
        private = domestic[PRIVATE] + irrigation[PRIVATE]
        mill = pump_minute(mill_river_l, prior_meter_m3, mill_head_m, mill_efficiency)
        return {
            "ccid_domestic_l": domestic[CCID], "ccid_irrigation_l": irrigation[CCID],
            "grasshoppers_water_l": commercial,
            "ccid_intake_l": district_intake, "ccid_loss_l": district_intake - delivered,
            "private_domestic_l": domestic[PRIVATE], "private_irrigation_l": irrigation[PRIVATE],
            "private_withdrawal_l": private, **mill,
            "total_withdrawal_l": district_intake + private + mill["mill_river_l"],
        }
