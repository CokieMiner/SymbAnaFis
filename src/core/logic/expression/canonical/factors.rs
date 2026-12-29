//! Canonical two-factor split of an exact integer product beyond the backend.
//!
//! A product of exact integer literals whose value exceeds the integer tier
//! cannot fold, and the normal form keeps every factor unfolded. Splitting the
//! value into its smallest divisor and the largest cofactor that both fit keeps
//! the largest exact part representable and makes the form depend on the value
//! alone, so products reached along different paths collapse to the same pair.
//!
//! The split needs the prime factorization of the value: with only the original
//! factors, the smallest factor of a two-factor product is one of them, which
//! sorting already gives.
//!
//! Every kernel returns `None` instead of wrapping, reducing modulo zero, or
//! publishing a pair it could not prove, so a declined split leaves the product
//! exactly as it was built.

use core::cmp::Reverse;

use alloc::vec::Vec;

use super::Node;

/// The largest magnitude an exact integer literal holds.
const MAX: u128 = 9_223_372_036_854_775_807;

/// The most search nodes the cofactor search may visit before declining.
const SEARCH_BUDGET: usize = 1 << 16;

/// The most cycle steps one factorization attempt may spend.
const POLLARD_BUDGET: usize = 1 << 20;

/// The most steps one Brent block covers before it stops doubling.
const POLLARD_BLOCK: usize = 1 << 14;

/// A deterministic base set that decides primality for every `u64`.
const MILLER_RABIN_BASES: [u64; 12] = [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37];

impl Node {
    /// The smallest factor and the largest cofactor of `values` that both fit
    /// the integer literal tier, with their product equal to the product of
    /// `values`.
    ///
    /// Returns `None` when a value is zero, when the product fits (the fold
    /// handles it), when the product exceeds `u128`, when a factor cannot be
    /// decomposed, or when no two representable factors exist. The sign of the
    /// product sits on the smaller factor.
    pub fn split_exact_product(values: &[i64]) -> Option<(i64, i64)> {
        if values.len() < 2 {
            return None;
        }
        let mut negative = false;
        let mut primes = Vec::new();
        for &value in values {
            if value == 0 {
                return None;
            }
            if value < 0 {
                negative = !negative;
            }
            factor_into(value.unsigned_abs(), &mut primes)?;
        }
        primes.sort_unstable();
        let product = primes
            .iter()
            .try_fold(1_u128, |total, &prime| total.checked_mul(u128::from(prime)))?;
        if product <= MAX || product > MAX.saturating_mul(MAX) {
            return None;
        }
        let (small, large) = smallest_split(&grouped(&primes))?;
        let factor = i64::try_from(small).ok()?;
        let cofactor = i64::try_from(large).ok()?;
        Some((
            if negative {
                factor.checked_neg()?
            } else {
                factor
            },
            cofactor,
        ))
    }
}

/// The distinct primes with their multiplicities, largest prime first.
fn grouped(primes: &[u64]) -> Vec<(u64, u32)> {
    let mut groups: Vec<(u64, u32)> = Vec::new();
    for &prime in primes {
        match groups.last_mut() {
            Some((known, count)) if *known == prime => {
                *count = count.saturating_add(1);
            }
            _ => groups.push((prime, 1)),
        }
    }
    groups.sort_unstable_by_key(|entry| Reverse(entry.0));
    groups
}

/// The smallest factor and the largest cofactor of the product of `groups`,
/// when both fit [`MAX`].
fn smallest_split(groups: &[(u64, u32)]) -> Option<(u128, u128)> {
    let mut suffix = Vec::with_capacity(groups.len());
    let mut remaining = 1_u128;
    for &(prime, exponent) in groups.iter().rev() {
        remaining = remaining.saturating_mul(power(u128::from(prime), exponent));
        suffix.push(remaining);
    }
    suffix.reverse();
    let mut search = Search {
        groups,
        suffix: &suffix,
        budget: SEARCH_BUDGET,
        best: greedy(groups),
    };
    search.visit(0, 1, 1);
    // An exhausted search could publish a pair another visit order would not
    // reproduce, so it declines instead.
    if search.budget == 0 {
        return None;
    }
    search.best
}

/// A deterministic split used as the search's first bound: the largest primes
/// first, each taken as often as the cofactor bound admits.
fn greedy(groups: &[(u64, u32)]) -> Option<(u128, u128)> {
    let mut small = 1_u128;
    let mut large = 1_u128;
    for &(root, exponent) in groups {
        let prime = u128::from(root);
        let mut taken = 0_u32;
        while taken < exponent {
            match large.checked_mul(prime) {
                Some(next) if next <= MAX => {
                    large = next;
                    taken = taken.saturating_add(1);
                }
                _ => break,
            }
        }
        small = small.checked_mul(power(prime, exponent.saturating_sub(taken)))?;
        if small > MAX {
            return None;
        }
    }
    Some((small, large))
}

/// Exhaustive over the prime multiplicities: the largest cofactor not exceeding
/// [`MAX`] wins, which is the smallest factor.
struct Search<'groups> {
    groups: &'groups [(u64, u32)],
    suffix: &'groups [u128],
    budget: usize,
    best: Option<(u128, u128)>,
}

impl Search<'_> {
    /// Assigns the multiplicities of `groups[index..]` to the two factors,
    /// carrying the smallest factor and the largest one, both bounded by
    /// [`MAX`], built so far.
    fn visit(&mut self, index: usize, small: u128, large: u128) {
        if self.budget == 0 {
            return;
        }
        self.budget = self.budget.saturating_sub(1);
        if let Some((_, best_large)) = self.best
            && large.saturating_mul(self.suffix.get(index).copied().unwrap_or(1)) <= best_large
        {
            return;
        }
        let Some(&(root, exponent)) = self.groups.get(index) else {
            if self.best.is_none_or(|(_, best_large)| large > best_large) {
                self.best = Some((small, large));
            }
            return;
        };
        let prime = u128::from(root);
        for take in 0..=exponent {
            if let (Some(next_large), Some(next_small)) = (
                large.checked_mul(power(prime, take)),
                small.checked_mul(power(prime, exponent.saturating_sub(take))),
            ) && next_large <= MAX
                && next_small <= MAX
            {
                self.visit(index.saturating_add(1), next_small, next_large);
            }
        }
    }
}

/// `base ^ exponent` in `u128`, saturating at the type maximum.
fn power(base: u128, exponent: u32) -> u128 {
    let mut result = 1_u128;
    for _ in 0..exponent {
        result = result.saturating_mul(base);
    }
    result
}

/// Pushes the prime factors of `magnitude`, with multiplicity, ascending.
///
/// Declines when a composite cannot be split within the budget, and when the
/// factors do not multiply back to `magnitude`, so a composite misclassified as
/// prime can never reach the split.
fn factor_into(magnitude: u64, primes: &mut Vec<u64>) -> Option<()> {
    let mut found = Vec::new();
    let mut pending = Vec::new();
    pending.push(magnitude);
    while let Some(value) = pending.pop() {
        if value < 2 {
            continue;
        }
        if is_prime(value)? {
            found.push(value);
            continue;
        }
        let divisor = pollard(value)?;
        pending.push(divisor);
        pending.push(value.checked_div(divisor)?);
    }
    let rebuilt = found
        .iter()
        .try_fold(1_u64, |total, &prime| total.checked_mul(prime))?;
    if rebuilt != magnitude {
        return None;
    }
    found.sort_unstable();
    primes.extend(found);
    Some(())
}

/// Whether `value` is prime, by deterministic Miller-Rabin over [`u64`].
fn is_prime(value: u64) -> Option<bool> {
    if value < 2 {
        return Some(false);
    }
    for base in MILLER_RABIN_BASES {
        if value.checked_rem(base)? == 0 {
            return Some(value == base);
        }
    }
    let mut odd = value.saturating_sub(1);
    let mut shift = 0_u32;
    while odd & 1 == 0 {
        odd >>= 1;
        shift = shift.saturating_add(1);
    }
    let last = value.saturating_sub(1);
    for base in MILLER_RABIN_BASES {
        let mut witness = pow_mod(base, odd, value)?;
        if witness == 1 || witness == last {
            continue;
        }
        let mut composite = true;
        for _ in 1..shift {
            witness = mul_mod(witness, witness, value)?;
            if witness == last {
                composite = false;
                break;
            }
        }
        if composite {
            return Some(false);
        }
    }
    Some(true)
}

/// A nontrivial divisor of the composite `value`, by Brent's variant of
/// Pollard's rho over deterministic cycles.
///
/// The tortoise is pinned at the start of a block, the hare runs through it, and
/// one gcd covers the block; a block whose batch gcd collapses to `value` is
/// replayed step by step before the next cycle is tried.
fn pollard(value: u64) -> Option<u64> {
    if value.checked_rem(2)? == 0 {
        return Some(2);
    }
    for constant in 1_u64..=8 {
        let mut tortoise = 2_u64;
        let mut hare = step(tortoise, constant, value)?;
        let mut block = 1_usize;
        let mut steps = 0_usize;
        let mut product = 1_u64;
        while steps < POLLARD_BUDGET {
            let mut collapsed = false;
            for _ in 0..block {
                hare = step(hare, constant, value)?;
                product = mul_mod(product, hare.abs_diff(tortoise), value)?;
                steps = steps.saturating_add(1);
            }
            let divisor = gcd(product, value)?;
            if divisor == value {
                collapsed = true;
            } else if divisor != 1 {
                return Some(divisor);
            }
            tortoise = hare;
            block = if block < POLLARD_BLOCK {
                block.saturating_mul(2)
            } else {
                block
            };
            if collapsed {
                let mut retry = tortoise;
                for _ in 0..block {
                    retry = step(retry, constant, value)?;
                    let candidate = gcd(retry.abs_diff(tortoise), value)?;
                    if candidate != 1 && candidate != value {
                        return Some(candidate);
                    }
                }
                break;
            }
        }
    }
    None
}

/// `value * value + constant` modulo `modulus`.
fn step(value: u64, constant: u64, modulus: u64) -> Option<u64> {
    add_mod(mul_mod(value, value, modulus)?, constant, modulus)
}

/// `left * right` modulo `modulus`, or `None` for a zero modulus.
fn mul_mod(left: u64, right: u64, modulus: u64) -> Option<u64> {
    let product = u128::from(left).checked_mul(u128::from(right))?;
    u64::try_from(product.checked_rem(u128::from(modulus))?).ok()
}

/// `left + right` modulo `modulus`, or `None` for a zero modulus.
fn add_mod(left: u64, right: u64, modulus: u64) -> Option<u64> {
    let sum = u128::from(left).checked_add(u128::from(right))?;
    u64::try_from(sum.checked_rem(u128::from(modulus))?).ok()
}

/// `base ^ exponent` modulo `modulus`, or `None` for a zero modulus.
fn pow_mod(base: u64, exponent: u64, modulus: u64) -> Option<u64> {
    let mut result = 1_u64;
    let mut factor = base.checked_rem(modulus)?;
    let mut remaining = exponent;
    while remaining != 0 {
        if remaining & 1 == 1 {
            result = mul_mod(result, factor, modulus)?;
        }
        factor = mul_mod(factor, factor, modulus)?;
        remaining >>= 1;
    }
    Some(result)
}

/// The greatest common divisor of two magnitudes, or `None` for a zero pair.
fn gcd(left: u64, right: u64) -> Option<u64> {
    let mut a = left;
    let mut b = right;
    while b != 0 {
        let remainder = a.checked_rem(b)?;
        a = b;
        b = remainder;
    }
    (a != 0).then_some(a)
}
