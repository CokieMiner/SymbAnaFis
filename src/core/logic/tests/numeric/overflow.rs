//! Exact integer products beyond the backend: the canonical two-factor split.

use core::ops::Mul;

use alloc::vec::Vec;

use num_anafis::{Number, Real};
use proptest::{arbitrary::any, prop_assert, prop_assert_eq, proptest};

use crate::core::{Expr, ExprView};

/// The integer value of an exact real literal.
fn integer(value: &Number) -> Option<i64> {
    match value.components() {
        (Real::Int(real), Real::Int(0)) => Some(*real),
        _ => None,
    }
}

/// The integer literals of a number or a product of numbers, in canonical order.
fn literals(expression: &Expr) -> Option<Vec<i64>> {
    if let ExprView::Number(value) = expression.view() {
        return Some(alloc::vec![integer(value)?]);
    }
    let ExprView::Product(factors) = expression.view() else {
        return None;
    };
    factors.iter().map(literal).collect()
}

/// The integer a factor stands for, or `None` when it is not an exact literal.
fn literal(factor: &Expr) -> Option<i64> {
    let ExprView::Number(value) = factor.view() else {
        return None;
    };
    integer(value)
}

proptest! {
    /// The split is value-preserving, keeps every factor representable, keeps
    /// the smaller factor first, and is stable under a rebuild.
    #[test]
    fn pending_integer_products_keep_their_exact_value_and_representable_factors(
        left in any::<i64>(),
        right in any::<i64>(),
    ) {
        let product = Mul::mul(Expr::number(left), Expr::number(right));
        let factors = literals(&product).expect("a product of integers stays a product of integers");
        let expected = i128::from(left)
            .checked_mul(i128::from(right))
            .expect("two i64 factors fit an i128 product");
        let rebuilt = factors
            .iter()
            .try_fold(1_i128, |total, &factor| total.checked_mul(i128::from(factor)));
        prop_assert_eq!(rebuilt, Some(expected));
        for &factor in &factors {
            prop_assert!(factor.unsigned_abs() <= i64::MAX.unsigned_abs());
        }
        if let [small, large] = factors.as_slice() {
            prop_assert!(small.unsigned_abs() <= large.unsigned_abs());
            prop_assert_eq!(
                &Mul::mul(Expr::number(*small), Expr::number(*large)),
                &product,
                "the split pair rebuilds the same canonical product"
            );
        }
    }
}

#[test]
fn pending_literals_split_into_the_smallest_factor_and_largest_cofactor() {
    // 2^80: the largest cofactor is 2^62, so the smallest factor is 2^18.
    let square = Mul::mul(Expr::number(1_i64 << 40), Expr::number(1_i64 << 40));
    assert_eq!(
        literals(&square),
        Some(alloc::vec![1_i64 << 18, 1_i64 << 62])
    );

    // A semiprime keeps its large prime whole: 6 = 2 * 3 leaves 2 behind.
    let semiprime = Mul::mul(Expr::number(6), Expr::number(1_832_624_140_942_590_534_i64));
    assert_eq!(
        literals(&semiprime),
        Some(alloc::vec![2, 5_497_872_422_827_771_602_i64])
    );

    // The sign of the product stays on the smaller factor.
    let negative = Mul::mul(
        Expr::number(-6),
        Expr::number(1_832_624_140_942_590_534_i64),
    );
    assert_eq!(
        literals(&negative),
        Some(alloc::vec![-2, 5_497_872_422_827_771_602_i64])
    );

    // Three pending literals collapse into the same pair: 2^110 = 2^48 * 2^62.
    let chained = Mul::mul(
        Mul::mul(Expr::number(1_i64 << 50), Expr::number(1_i64 << 50)),
        Expr::number(1_i64 << 10),
    );
    assert_eq!(
        literals(&chained),
        Some(alloc::vec![1_i64 << 48, 1_i64 << 62])
    );
}

#[test]
fn products_without_a_representable_split_and_fitting_products_are_left_alone() {
    // 2^140 exceeds i64::MAX squared, so the last product keeps three literals.
    // The inner 2^100 fits, and splits into 2^38 * 2^62.
    let too_large = Mul::mul(
        Mul::mul(Expr::number(1_i64 << 50), Expr::number(1_i64 << 50)),
        Expr::number(1_i64 << 40),
    );
    assert_eq!(
        literals(&too_large),
        Some(alloc::vec![1_i64 << 38, 1_i64 << 40, 1_i64 << 62])
    );

    // 2^125 fits i64::MAX squared but no two i64 factors exist: the largest
    // cofactor 2^62 leaves 2^63 behind. The pair is declined, not approximated.
    let unreachable = Mul::mul(
        Mul::mul(Expr::number(1_i64 << 50), Expr::number(1_i64 << 50)),
        Expr::number(1_i64 << 25),
    );
    assert_eq!(
        literals(&unreachable),
        Some(alloc::vec![1_i64 << 25, 1_i64 << 38, 1_i64 << 62])
    );

    // A product that fits folds into one literal, so there is nothing to split.
    assert_eq!(
        literals(&Mul::mul(Expr::number(3), Expr::number(4))),
        Some(alloc::vec![12])
    );

    // A float factor is not an exact integer product, so no split applies.
    let mixed = Mul::mul(Expr::number(1_i64 << 40), Expr::number(1.5));
    assert_eq!(literals(&mixed), None);
}
