//! Generated coverage for finite approximate builtin evaluation.

use alloc::vec;

use num_anafis::{Number, RationalType, Real};
use proptest::{prop_assert, prop_assert_eq, prop_assume, proptest};

use crate::{
    core::{Context, Expr, ExprView, Function, Substitution, Symbol, UserFunction},
    rewrite::{Pattern, RewriteRule},
};

fn assert_number(expression: &Expr, expected: Number, message: &str) {
    assert!(
        matches!(expression.view(), ExprView::Number(_)),
        "{message}"
    );
    assert_eq!(expression, &Expr::number(expected), "{message}");
}

fn assert_function(expression: &Expr, message: &str) {
    assert!(
        matches!(expression.view(), ExprView::Function { .. }),
        "{message}"
    );
}

proptest! {
    #[test]
    fn finite_float_square_roots_fold_without_losing_the_float_tier(input in 0.000_001_f64..=1_000_000.0_f64) {
        let expected = Number::from_float(input).sqrt();
        let folded = Expr::number(input).sqrt();
        prop_assert!(expected.is_finite());
        assert_number(&folded, expected, "finite approximate sqrt must fold");
        prop_assert!(folded.as_number().is_some_and(Number::is_float));
    }

    #[test]
    fn finite_float_sine_matches_the_numeric_backend(input in -1_000.0_f64..=1_000.0_f64) {
        let expected = Number::from_float(input).sin();
        let folded = Expr::number(input).sin();
        assert_number(&folded, expected, "finite approximate sine must fold");
        prop_assert!(folded.as_number().is_some_and(Number::is_float));
    }

    #[test]
    fn mixed_complex_components_fold_and_retain_an_approximate_component(
        real in -2.0_f64..=2.0_f64,
        imaginary in -2_i64..=2_i64,
    ) {
        let input = Number::from_complex(Number::from_float(real), Number::from_int(imaginary));
        let expected = input.sin();
        let folded = Expr::number(input).sin();
        assert_number(&folded, expected, "mixed complex sine must fold");
        let value = folded
            .as_number()
            .expect("mixed complex sine should produce a number");
        prop_assert!(!value.is_exact());
    }

    #[test]
    fn finite_binary_log_uses_value_first_backend_order(
        value in 0.1_f64..=1_000_000.0_f64,
        base in 1.1_f64..=10.0_f64,
    ) {
        let value_number = Number::from_float(value);
        let base_number = Number::from_float(base);
        let expected = value_number.log(&base_number);
        assert_number(
            &Expr::number(value).log(base),
            expected,
            "log(base, value) must pass value then base",
        );
    }

    #[test]
    fn mixed_binary_log_arguments_preserve_the_float_input(
        value in 1_i64..=1_000_000_i64,
        base in 1.1_f64..=10.0_f64,
    ) {
        let value_number = Number::from_int(value);
        let base_number = Number::from_float(base);
        let expected = value_number.log(&base_number);
        assert_number(
            &Expr::number(value).log(base),
            expected,
            "an approximate base must enable folding",
        );
    }

    #[test]
    fn integral_float_orders_are_valid_for_discrete_functions(order in 0_i32..=4_i32, value in -0.5_f64..=0.5_f64) {
        let order_float = f64::from(order);
        let value_number = Number::from_float(value);
        let order_number = Number::from_float(order_float);
        assert_number(
            &Expr::number(value).hermite(order_float),
            value_number.hermite(&order_number),
            "an integral float order must be accepted",
        );
    }

    #[test]
    fn higher_arity_functions_keep_argument_positions(
        degree in 0_i32..=3_i32,
        order in -2_i32..=2_i32,
        argument in 0.1_f64..=0.9_f64,
    ) {
        let negative_degree = degree
            .checked_neg()
            .expect("the generated degree is safely negatable");
        prop_assume!(order >= negative_degree && order <= degree);
        let degree_float = f64::from(degree);
        let order_float = f64::from(order);
        let degree_number = Number::from_float(degree_float);
        let order_number = Number::from_float(order_float);
        let argument_number = Number::from_float(argument);
        assert_number(
            &Expr::number(argument).assoc_legendre(degree_float, order_float),
            argument_number.assoc_legendre(&degree_number, &order_number),
            "assoc_legendre must preserve degree, order, and value positions",
        );
    }

    #[test]
    fn substitution_rebuilds_the_same_approximate_constructor(input in -1.0_f64..=1.0_f64) {
        let expression = Symbol::intern("numeric_approximate_rewrite_x")?.to_expr();
        let expected = Expr::number(input).sin();
        prop_assert_eq!(
            Substitution::new(expression.clone(), Expr::number(input)).apply_all(&expression.sin()),
            expected,
        );
    }

    #[test]
    fn rewrites_rebuild_approximate_cosine_calls(input in -1.0_f64..=1.0_f64) {
        let x = Symbol::intern("numeric_approximate_rewrite_edge")?.to_expr();
        let capture = Pattern::capture("argument", None);
        let rule = RewriteRule::new(capture.sin(), capture.cos())
            .expect("valid rewrite rule");
        let rewritten = rule.apply_all(&x.sin(), usize::MAX, None)
            .expect("unrestricted matching cannot exhaust a limit");
        let expected = Expr::number(Number::from_float(input).cos());
        prop_assert_eq!(
            Substitution::new(x, Expr::number(input)).apply_all(&rewritten),
            expected,
        );
    }

    #[test]
    fn continuous_hermite_degrees_preserve_real_and_reject_unproved_complex(
        degree in 0_i32..=6,
        offset in -0.49_f64..=0.49,
        imaginary in 0.1_f64..=2.0,
        input in -1.0_f64..=1.0,
    ) {
        let receiver = Number::from_float(input);
        let real = f64::from(degree) + offset;
        let complex_order = Number::from_complex(
            Number::from_float(real), Number::from_float(imaginary),
        );
        let expected_real = receiver.hermite(&Number::from_float(real));
        let expected_complex = receiver.hermite(&complex_order);
        prop_assume!(expected_real.is_finite());
        prop_assert_eq!(Expr::number(receiver.clone()).hermite(real), Expr::number(expected_real));
        if expected_complex.is_finite() {
            prop_assert_eq!(Expr::number(receiver).hermite(complex_order), Expr::number(expected_complex));
        } else {
            assert_function(&Expr::number(receiver).hermite(complex_order), "unproved complex hermite stays symbolic");
        }
    }

    #[test]
    fn unrepresentable_hermite_degrees_remain_symbolic(
        degree in f64::from_bits(0x43e0_0000_0000_0000)..=f64::MAX,
        input in -1.0_f64..=1.0_f64,
    ) {
        prop_assert!(matches!(Expr::number(input).hermite(degree).view(), ExprView::Function { .. }), "an unrepresentable degree stays symbolic");
    }

    #[test]
    fn exact_bases_with_approximate_exponents_fold_symmetrically(
        base in 1_i64..=100_i64,
        exponent in 0.1_f64..=5.0_f64,
    ) {
        let expected = Number::from_int(base)
            .checked_pow(&Number::from_float(exponent))
            .expect("bounded positive base and exponent fit");
        prop_assert!(expected.is_finite());
        assert_number(
            &Expr::number(base).pow(exponent),
            expected,
            "an approximate exponent must fold an exact base",
        );
    }
}

#[test]
fn signed_zero_is_preserved_by_approximate_sine() {
    let expression = Expr::number(-0.0).sin();
    let (real, _) = expression
        .as_number()
        .expect("finite approximate sine should fold")
        .components();
    assert!(matches!(real, Real::Float(_)));
    assert_eq!(real.to_f64().to_bits(), (-0.0_f64).to_bits());
}

#[test]
fn continuous_degrees_fold_and_nonfinite_calls_remain_symbolic() {
    let half = Expr::number(Number::from_float(0.25));
    assert_number(
        &half.hermite(1.5),
        Number::from_float(0.25).hermite(&Number::from_float(1.5)),
        "Hermite retains its continuous degree",
    );
    for input in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        assert_function(&Expr::number(input).sin(), "nonfinite inputs stay symbolic");
    }
    assert_function(
        &Expr::number(f64::INFINITY).tanh(),
        "an infinite tanh input stays symbolic",
    );
    assert_function(
        &Expr::number(0.0).ln(),
        "a nonfinite logarithm result stays symbolic",
    );
}

#[test]
fn invalid_arities_fail_and_custom_and_rational_calls_remain_symbolic() {
    assert!(
        Function::builtin("sin")
            .expect("sine is a known builtin")
            .call(vec![Expr::number(0.0), Expr::number(1.0)])
            .is_err()
    );
    assert!(Function::builtin("numeric_unknown_approximate").is_none());
    let context = Context::new().expect("context");
    let local = context
        .register_function("custom_sin", UserFunction::new(1..=1))
        .expect("the custom name is unbound");
    assert_function(
        &local
            .call(vec![Expr::number(0.0)])
            .expect("the custom function is unary"),
        "registered custom functions remain symbolic",
    );

    let half = Expr::number(Number::from_rational(
        RationalType::new(1, 2).expect("valid rational"),
    ));
    assert_function(&half.sin(), "rational sine remains symbolic");
    assert_function(&half.sqrt(), "rational square root remains symbolic");
}

#[test]
fn exact_base_approximate_exponent_and_underflow_edges() {
    assert_number(
        &Expr::number(2).pow(3.0),
        Number::from_float(8.0),
        "2 ^ 3.0 must fold to 8.0",
    );
    assert_number(
        &Expr::number(2).pow(0.5),
        Number::from_int(2)
            .checked_pow(&Number::from_float(0.5))
            .expect("sqrt(2.0) fits"),
        "2 ^ 0.5 must fold",
    );
    assert_number(
        &Expr::number(0).pow(2.0),
        Number::from_float(0.0),
        "0 ^ 2.0 must fold to 0.0",
    );
    assert!(matches!(
        Expr::number(0.5).pow(10_000.0).view(),
        ExprView::Pow(..)
    ));
    assert!(matches!(
        Expr::number(2).pow(-10_000.0).view(),
        ExprView::Div(unit, denominator)
            if unit.is_exact_one() && matches!(denominator.view(), ExprView::Pow(..))
    ));
    assert!(matches!(
        Expr::number(0).pow(-2.0).view(),
        ExprView::Div(unit, denominator)
            if unit.is_exact_one() && denominator == &Expr::number(0.0)
    ));
    assert!(matches!(Expr::number(0).pow(0.0).view(), ExprView::Pow(..)));
}
