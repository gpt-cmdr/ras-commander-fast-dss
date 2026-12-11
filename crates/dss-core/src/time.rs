//! HEC time base shared by the DSS6 and DSS7 readers.
//!
//! HEC julian day 1 is 1900-01-01 (`heclib_c/src/Utilities/julianToYearMonthDay.c`;
//! day 0 is 1899-12-31). Times in this crate are whole seconds since 1899-12-31 00:00,
//! so `julian * 86_400 + seconds_of_day`. HEC's 24:00 convention (day `j`, 86400 s) is the
//! same instant as day `j + 1`, 0 s; [`hec_seconds`] accepts it and [`split`] can produce
//! it on request. No time zone is ever applied.

/// Seconds per day.
pub const DAY: i64 = 86_400;

/// Seconds since 1899-12-31 00:00 for a HEC julian day and seconds past midnight.
/// `seconds` may be 86400 (24:00 of `julian`). Out-of-range results
/// saturate to `i64::MIN` or `i64::MAX`.
pub fn hec_seconds(julian: i64, seconds: i64) -> i64 {
    wide_hec_seconds(julian, seconds).clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64
}

/// Like [`hec_seconds`], but returns `None` if the result is outside the `i64` range.
pub fn checked_hec_seconds(julian: i64, seconds: i64) -> Option<i64> {
    i64::try_from(wide_hec_seconds(julian, seconds)).ok()
}

fn wide_hec_seconds(julian: i64, seconds: i64) -> i128 {
    // The seconds offset can bring an out-of-range day back into range.
    i128::from(julian) * i128::from(DAY) + i128::from(seconds)
}

/// Split seconds since the HEC epoch into (julian day, seconds of day).
/// With `end_of_day`, midnight is returned as 24:00 of the previous day, as HEC
/// displays end-of-period stamps.
pub fn split(t: i64, end_of_day: bool) -> (i64, i64) {
    let (mut j, mut s) = (t.div_euclid(DAY), t.rem_euclid(DAY));
    if end_of_day && s == 0 {
        j -= 1;
        s = DAY;
    }
    (j, s)
}

/// Civil date (year, month, day) for a HEC julian day (proleptic Gregorian).
pub fn julian_to_ymd(julian: i64) -> (i64, u32, u32) {
    // Days since 1970-01-01: HEC julian 25568 is 1970-01-01.
    civil_from_days(i128::from(julian) - 25_568)
}

/// HEC julian day for a civil date (proleptic Gregorian).
/// Out-of-range results saturate to `i64::MIN` or `i64::MAX`.
pub fn ymd_to_julian(year: i64, month: u32, day: u32) -> i64 {
    (days_from_civil(year, month, day) + 25_568).clamp(i128::from(i64::MIN), i128::from(i64::MAX))
        as i64
}

// Howard Hinnant's civil-date algorithms (public domain), on days since 1970-01-01.
fn days_from_civil(y: i64, m: u32, d: u32) -> i128 {
    let y = i128::from(y) - i128::from(m <= 2);
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (i128::from(m) + 9) % 12;
    let doy = (153 * mp + 2) / 5 + i128::from(d) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

fn civil_from_days(z: i128) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let y = (yoe + era * 400 + i128::from(m <= 2)).clamp(i128::from(i64::MIN), i128::from(i64::MAX))
        as i64;
    (y, m, d)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn epoch_and_known_dates() {
        assert_eq!(julian_to_ymd(1), (1900, 1, 1));
        assert_eq!(julian_to_ymd(0), (1899, 12, 31));
        assert_eq!(ymd_to_julian(1970, 1, 1), 25_568);
        assert_eq!(ymd_to_julian(2000, 1, 1), 36_525);
        assert_eq!(julian_to_ymd(ymd_to_julian(2024, 2, 29)), (2024, 2, 29));
        assert_eq!(julian_to_ymd(-1), (1899, 12, 30));
    }

    #[test]
    fn hec_seconds_at_i64_boundaries() {
        let (min_day, min_seconds) = split(i64::MIN, false);
        let (max_day, max_seconds) = split(i64::MAX, false);
        for (julian, seconds, expected) in [
            (min_day, min_seconds, i64::MIN),
            (max_day, max_seconds, i64::MAX),
            (1, i64::MIN, i64::MIN + DAY),
            (-1, i64::MAX, i64::MAX - DAY),
            (100, DAY, 101 * DAY),
        ] {
            assert_eq!(checked_hec_seconds(julian, seconds), Some(expected));
            assert_eq!(hec_seconds(julian, seconds), expected);
        }

        for (julian, seconds, limit) in [
            (min_day, min_seconds - 1, i64::MIN),
            (max_day, max_seconds + 1, i64::MAX),
            (i64::MIN, i64::MAX, i64::MIN),
            (i64::MAX, i64::MIN, i64::MAX),
        ] {
            assert_eq!(checked_hec_seconds(julian, seconds), None);
            assert_eq!(hec_seconds(julian, seconds), limit);
        }
    }

    #[test]
    fn twenty_four_hundred_round_trips() {
        let t = hec_seconds(100, DAY);
        assert_eq!(t, hec_seconds(101, 0));
        assert_eq!(split(t, true), (100, DAY));
        assert_eq!(split(t, false), (101, 0));
        assert_eq!(split(hec_seconds(5, 3600), true), (5, 3600));
    }

    #[test]
    fn civil_conversions_do_not_overflow_at_i64_extremes() {
        let (_, m_min, d_min) = julian_to_ymd(i64::MIN);
        assert!((1..=12).contains(&m_min) && (1..=31).contains(&d_min));
        let (_, m_max, d_max) = julian_to_ymd(i64::MAX);
        assert!((1..=12).contains(&m_max) && (1..=31).contains(&d_max));
        assert_eq!(ymd_to_julian(i64::MIN, 1, 1), i64::MIN);
        assert_eq!(ymd_to_julian(i64::MAX, 12, 31), i64::MAX);
    }
}
