"""Physical size priors. Every value is an assumption that is reported with the result.

The values are deliberately wide. They are NOT fitted to any CityLens scene and must
never be tuned on the organisers' reference dimensions (that would leak ground truth).

Sources (see README for discussion):
* Adult stature: NCD Risk Factor Collaboration, eLife 2016;5:e13410 - Russian adults born
  in the 1990s are roughly 176-178 cm (men) and 164-166 cm (women). A mixed street
  population with footwear and the loose top of a detector box gives a bbox height of
  about 1.70 m; we use 1.70 +/- 0.05 m systematic uncertainty of the population mean and
  0.09 m individual spread (sex mix, children, posture, box jitter).
* Passenger cars: typical European/Russian fleet, B-D segment and crossovers:
  length 4.0-4.9 m, width 1.70-1.90 m (without mirrors), height 1.40-1.75 m.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PersonPrior:
    mean_m: float = 1.70
    mean_sd_m: float = 0.05      # systematic: unknown population mean / detector bias
    individual_sd_m: float = 0.09  # random: per track
    # A body has depth: the box bottom is the nearest foot and the box top the farthest
    # part of the head. Modelled as a vertical cylinder with these horizontal radii.
    foot_radius_m: float = 0.12
    head_radius_m: float = 0.09

    def describe(self) -> str:
        return (f"pedestrian_bbox_height ~ N({self.mean_m:.2f} m, {self.individual_sd_m:.2f} m) per track; "
                f"population mean uncertain by +/-{self.mean_sd_m:.2f} m")


@dataclass(frozen=True)
class VehiclePrior:
    length_m: tuple[float, float] = (4.50, 0.30)  # mean, sd
    width_m: tuple[float, float] = (1.80, 0.07)
    height_m: tuple[float, float] = (1.52, 0.12)

    def describe(self) -> str:
        return ("passenger_car L={:.2f}+/-{:.2f} W={:.2f}+/-{:.2f} H={:.2f}+/-{:.2f} m".format(
            *self.length_m, *self.width_m, *self.height_m))


@dataclass(frozen=True)
class Priors:
    person: PersonPrior = field(default_factory=PersonPrior)
    vehicle: VehiclePrior = field(default_factory=VehiclePrior)
    # Search ranges, wide enough for any street CCTV camera.
    focal_range_fraction_of_width: tuple[float, float] = (0.35, 6.0)
    tilt_range_deg: tuple[float, float] = (0.5, 85.0)
    roll_range_deg: tuple[float, float] = (-20.0, 20.0)
    height_range_m: tuple[float, float] = (2.5, 80.0)  # street CCTV is mounted above head height
