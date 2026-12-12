"""Offline cross-checks. Run with Node and Astropy in a research environment."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

try:
    import astropy.units as u
    from astropy.coordinates import AltAz, EarthLocation, SkyCoord, TETE, get_body, get_sun
    from astropy.time import Time
    from astropy.utils import iers
except ImportError:
    u = None


APP = Path(__file__).resolve().parents[1] / "lbt_observer_app" / "static" / "app.js"
CASES = [
    ("2026-01-05T03:35:00", 55, 24),
    ("2026-03-21T08:30:00", 166, -10),
    ("2026-06-15T06:10:00", 275, 12),
    ("2026-09-18T10:20:00", 26, 60),
    ("2026-12-10T12:51:00", 105, 33),
]


def planner_results(cases):
    script = """
    const fs = require('fs'), vm = require('vm');
    const sandbox = vm.createContext({document:{addEventListener(){}}, cases:JSON.parse(process.argv[2])});
    vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
    const rows = vm.runInContext(`cases.map(([stamp,ra,dec]) => {
      const d = new Date(stamp + "Z");
      const m = computeCurrentTargetMetric({raDeg:ra, decDeg:dec}, currentObservingContext(d));
      return {...m, pa:parallacticAngle(ra,dec,d), events:solarEventsForSelectedNight(d)};
    })`, sandbox);
    console.log(JSON.stringify(rows));
    """
    return json.loads(subprocess.check_output(["node", "-e", script, str(APP), json.dumps(cases)]))


def angle_error(a, b):
    return abs((a - b + 180) % 360 - 180)


@unittest.skipUnless(u is not None and shutil.which("node"), "Requires Astropy and Node")
class AstronomyTests(unittest.TestCase):
    def test_geometry_and_twilight(self):
        with iers.conf.set_temp("auto_download", False), iers.conf.set_temp("auto_max_age", None):
            # Keep a historical sample for installations with old bundled IERS data.
            self.check_geometry([(stamp.replace("2026", "2020"), ra, dec) for stamp, ra, dec in CASES])

    def test_geometry_2026(self):
        with iers.conf.set_temp("auto_download", False), iers.conf.set_temp("auto_max_age", None):
            if iers.IERS_Auto.open()["MJD"][-1].value < Time("2026-12-11").mjd:
                self.skipTest("Bundled IERS table predates the December 2026 sample")
            self.check_geometry(CASES)

    def check_geometry(self, cases):
        site = EarthLocation.from_geodetic(-109.8891*u.deg, 32.7013*u.deg, 3269*u.m)
        rows = planner_results(cases)
        times = Time([c[0] for c in cases], location=site)
        # The planner consumes RA/Dec as supplied, interpreted as equinox of date.
        frame = TETE(obstime=times, location=site)
        target = SkyCoord([c[1] for c in cases]*u.deg, [c[2] for c in cases]*u.deg, frame=frame)
        sky = AltAz(obstime=times, location=site, pressure=0*u.hPa)
        altaz = target.transform_to(sky)
        ha = times.sidereal_time("apparent") - target.ra
        zenith = SkyCoord(az=[0]*len(rows)*u.deg, alt=[90]*len(rows)*u.deg, frame=sky).transform_to(frame)
        pa = target.position_angle(zenith)
        moon = get_body("moon", times, location=site).transform_to(sky)
        sep = altaz.separation(moon)
        for i, row in enumerate(rows):
            with self.subTest(time=cases[i][0]):
                self.assertAlmostEqual(row["alt"], altaz.alt.deg[i], delta=0.02)
                self.assertLess(angle_error(row["az"], altaz.az.deg[i]), 0.03)
                self.assertLess(angle_error(15 * row["haHours"], ha.deg[i]), 0.02)
                self.assertLess(angle_error(row["pa"], pa.deg[i]), 0.03)
                self.assertAlmostEqual(row["moonSep"], sep.deg[i], delta=2.5)
        for event, altitude in [("astroDusk", -18), ("astroDawn", -18), ("nauticalDawn", -12)]:
            crossings = Time([r["events"][event] for r in rows], location=site)
            horizon = AltAz(obstime=crossings, location=site, pressure=0*u.hPa)
            actual = get_sun(crossings).transform_to(horizon).alt.deg
            self.assertLess(max(abs(actual - altitude)), 0.03, event)
