//! Head-to-head comparison: **`SymbAnaFis`** vs **Symbolica** on a large expression.
//!
//! By default, each engine runs in its own isolated child process (`--engine symbanafis`
//! and `--engine symbolica`) so allocator state, CPU caches, and OS peak memory
//! (`VmHWM` / `VmRSS` on Linux) are measured cleanly without cross-engine interference.
//!
//! Usage:
//! - `cargo run --manifest-path examples/benchmarks/Cargo.toml --release --bin symbolica_comparison`
//! - `... -- --engine symbanafis` (isolated single-engine run, e.g. under `/usr/bin/time -v`)
//! - `... -- --engine symbolica`

#![expect(clippy::print_stderr, reason = "benchmark table output")]
#![expect(clippy::print_stdout, reason = "machine-readable child report output")]
#![expect(
    clippy::non_ascii_literal,
    reason = "Unicode table formatting and units"
)]
#![expect(
    clippy::arithmetic_side_effects,
    reason = "benchmark timing sums and node counts"
)]

use core::{hint::black_box, time::Duration};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::Instant,
};

use dotenvy::dotenv;
use symb_anafis::{Context, Expr, Program, SimplificationSequence, Symbol, Workspace};
use symbolica::{
    atom::{Atom, AtomCore, Indeterminate},
    evaluate::{ExpressionEvaluator, JITCompilationSettings, JITCompiledEvaluator},
    parser::ParseSettings,
    prelude::LicenseManager,
};

// ============================================================================
// Configuration
// ============================================================================

const EVAL_WARMUP: u32 = 10;
const EVAL_SAMPLES: usize = 50;
const EVAL_BATCH: u32 = 20;
const VAR_NAME: &str = "x6";
const FILE_PATH: &str = "data/big_expr.txt";

const PARAM_NAMES: [&str; 29] = [
    "alpha", "amuq", "ammu", "xcp1", "e1245", "xcp4", "e3e2", "e1234", "e2345", "e1235", "e1345",
    "amel2", "e2e1", "e5e2", "e4e2", "e3e1", "e4e1", "e5e1", "ammu2", "amuq2", "e5e3", "e4e3",
    "x5", "x6", "x1", "x3", "x4", "xcp3", "xcp2",
];

const INITIAL_VALUES: [f64; 29] = [
    0.1, 0.2, 0.3, 0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9,
    2.0, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9,
];

// ============================================================================
// Entry Point
// ============================================================================

fn main() {
    let mut engine: Option<&str> = None;
    let mut emit_report = false;
    let mut args = env::args().skip(1);

    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--engine" => match args.next().as_deref() {
                Some("symbanafis") => engine = Some("symbanafis"),
                Some("symbolica") => engine = Some("symbolica"),
                other => {
                    eprintln!("Error: --engine expects 'symbanafis' or 'symbolica', got {other:?}");
                    return;
                }
            },
            "--emit-report" => emit_report = true,
            "--help" | "-h" => {
                eprintln!(
                    "Usage: symbolica_comparison [--engine symbanafis|symbolica] [--emit-report]"
                );
                return;
            }
            other => {
                eprintln!("Error: unknown argument '{other}'");
                return;
            }
        }
    }

    if let Some(name) = engine {
        let report = if name == "symbanafis" {
            run_symbanafis()
        } else {
            run_symbolica()
        };
        if let Some(r) = report {
            if emit_report {
                println!("{}", r.encode());
            } else {
                print_single_engine(name, &r);
            }
        }
        return;
    }

    let (Some(saf), Some(sym)) = (spawn_worker("symbanafis"), spawn_worker("symbolica")) else {
        return;
    };
    print_comparison(&saf, &sym);
}

fn spawn_worker(engine: &str) -> Option<EngineReport> {
    let exe = env::current_exe().expect("failed to resolve current benchmark executable");
    let output = Command::new(exe)
        .args(["--engine", engine, "--emit-report"])
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .output()
        .expect("failed to spawn isolated engine worker");
    if !output.status.success() {
        eprintln!(
            "Error: isolated worker '{engine}' failed with status {}",
            output.status
        );
        return None;
    }
    let text = String::from_utf8(output.stdout).expect("worker stdout was not valid UTF-8");
    Some(EngineReport::decode(&text))
}

// ============================================================================
// Isolated Engine Runners
// ============================================================================

fn run_symbanafis() -> Option<EngineReport> {
    let expr_str = load_expression_file(FILE_PATH)?;
    let expr_len = expr_str.len();

    let ctx = Context::new().expect("context");
    let params: Vec<Symbol<'_>> = PARAM_NAMES
        .iter()
        .map(|name| ctx.symb(name).expect("SymbAnaFis symbol binding failed"))
        .collect();

    let t0 = Instant::now();
    let parsed_expr = ctx.parse(&expr_str).expect("SymbAnaFis parse failed");
    let parse_time = t0.elapsed();
    drop(expr_str);
    let parsed_dag_nodes = Some(parsed_expr.node_count());
    let rss_after_parse_kib = proc_kib("VmRSS:");

    let parsed = run_saf_stage(&parsed_expr, &params);

    let var = ctx.symb(VAR_NAME).expect("symbol lookup failed");
    let t1 = Instant::now();
    let deriv_expr = Expr::derivative(parsed_expr, var, 1);
    let diff_time = t1.elapsed();
    let deriv_dag_nodes = Some(deriv_expr.node_count());
    let rss_after_diff_kib = proc_kib("VmRSS:");

    let deriv = run_saf_stage(&deriv_expr, &params);
    Some(
        EngineReport {
            expr_len,
            parse_time,
            parsed_dag_nodes,
            rss_after_parse_kib,
            parsed,
            diff_time,
            deriv_dag_nodes,
            rss_after_diff_kib,
            deriv,
            peak_rss_kib: None,
        }
        .record_peak_rss(),
    )
}

fn run_saf_stage(expr: &Expr, params: &[Symbol<'_>]) -> StageReport {
    let raw_dag_nodes = expr.node_count();

    let t_simp = Instant::now();
    let simplified = SimplificationSequence::compilation()
        .simplify(expr)
        .expect("SymbAnaFis simplify failed")
        .into_expression();
    let simplify_time = t_simp.elapsed();
    let simp_dag_nodes = simplified.node_count();

    let t_vm = Instant::now();
    let vm = Program::<f64>::compile(&simplified, params).expect("SymbAnaFis compile failed");
    let vm_compile_time = t_vm.elapsed();

    let t_nat = Instant::now();
    let native = vm
        .with_native()
        .expect("SymbAnaFis native JIT compile failed");
    let native_lower_time = t_nat.elapsed();

    let rss_after_compile_kib = proc_kib("VmRSS:");
    let mut ws = Workspace::new();
    let vm_eval = measure_eval(|| {
        vm.eval_with(&mut ws, black_box(&INITIAL_VALUES))
            .expect("VM evaluation failed")
    });
    let native_eval = measure_eval(|| {
        native
            .eval_with(&mut ws, black_box(&INITIAL_VALUES))
            .expect("native evaluation failed")
    });

    StageReport {
        simplify_time: Some(simplify_time),
        vm_compile_time,
        native_lower_time: Some(native_lower_time),
        raw_dag_nodes: Some(raw_dag_nodes),
        simp_dag_nodes: Some(simp_dag_nodes),
        vm_instructions: vm.instruction_count(),
        registers: Some(vm.workspace_size()),
        native_bytes: Some(native.native_bytes().map_or(0, <[u8]>::len)),
        vm_eval,
        native_eval: Some(native_eval),
        rss_after_compile_kib,
    }
}

fn run_symbolica() -> Option<EngineReport> {
    dotenv().ok();
    if let Ok(key) = env::var("SYMBOLICA_LICENSE")
        && let Err(err) = LicenseManager::set_license_key(&key)
    {
        eprintln!("Warning: Symbolica license key failed: {err}");
    }

    let expr_str = load_expression_file(FILE_PATH)?;
    let expr_len = expr_str.len();

    let vars: Vec<Atom> = PARAM_NAMES
        .iter()
        .map(|name| {
            Atom::parse(*name, "global", ParseSettings::default())
                .expect("Symbolica symbol parse failed")
        })
        .collect();
    let var_indet: Indeterminate = Atom::parse(VAR_NAME, "global", ParseSettings::default())
        .expect("Symbolica parse var failed")
        .try_into()
        .expect("Symbolica var -> Indeterminate failed");

    let t0 = Instant::now();
    let parsed_expr =
        Atom::parse(&expr_str, "global", ParseSettings::default()).expect("Symbolica parse failed");
    let parse_time = t0.elapsed();
    drop(expr_str);
    let rss_after_parse_kib = proc_kib("VmRSS:");

    let parsed = run_sym_stage(&parsed_expr, &vars);

    let t1 = Instant::now();
    let deriv_expr = parsed_expr.derivative(var_indet);
    let diff_time = t1.elapsed();
    drop(parsed_expr);
    let rss_after_diff_kib = proc_kib("VmRSS:");

    let deriv = run_sym_stage(&deriv_expr, &vars);
    Some(
        EngineReport {
            expr_len,
            parse_time,
            parsed_dag_nodes: None,
            rss_after_parse_kib,
            parsed,
            diff_time,
            deriv_dag_nodes: None,
            rss_after_diff_kib,
            deriv,
            peak_rss_kib: None,
        }
        .record_peak_rss(),
    )
}

fn run_sym_stage(atom: &Atom, vars: &[Atom]) -> StageReport {
    let t_vm = Instant::now();
    let mut vm: ExpressionEvaluator<f64> = atom
        .evaluator(vars)
        .build()
        .expect("Symbolica VM compile failed")
        .map_coeff(&|coeff| coeff.re.to_f64());
    let vm_compile_time = t_vm.elapsed();

    let t_nat = Instant::now();
    let (mut native, native_lower_time): (Option<JITCompiledEvaluator<f64>>, Option<Duration>) =
        match vm.jit_compile(JITCompilationSettings::default()) {
            Ok(compiled) => (Some(compiled), Some(t_nat.elapsed())),
            Err(err) => {
                eprintln!("Warning: Symbolica native JIT failed: {err}");
                (None, None)
            }
        };

    let rss_after_compile_kib = proc_kib("VmRSS:");
    let vm_instructions = vm.export_instructions().instructions.len();
    let vm_eval = measure_eval(|| vm.evaluate_single(black_box(&INITIAL_VALUES)));
    let native_eval = native.as_mut().map(|nat| {
        let mut out = [0.0];
        measure_eval(|| {
            nat.evaluate(black_box(&INITIAL_VALUES), &mut out);
            out[0]
        })
    });

    StageReport {
        simplify_time: None,
        vm_compile_time,
        native_lower_time,
        raw_dag_nodes: None,
        simp_dag_nodes: None,
        vm_instructions,
        registers: None,
        native_bytes: None,
        vm_eval,
        native_eval,
        rss_after_compile_kib,
    }
}

// ============================================================================
// Report Rendering
// ============================================================================

fn print_comparison(saf: &EngineReport, sym: &EngineReport) {
    table::banner("Benchmark: SymbAnaFis vs Symbolica (isolated processes)");
    eprintln!(
        "Input: {FILE_PATH} ({} chars) | Params: {} | Diff var: {VAR_NAME} | Eval: {EVAL_WARMUP} warmup + {EVAL_SAMPLES}×{EVAL_BATCH}",
        fmt_count(saf.expr_len),
        PARAM_NAMES.len(),
    );

    table::header("Phase 1: Parsing", "Metric");
    table::dur("Parse time", saf.parse_time, Some(sym.parse_time));
    table::count("DAG nodes", saf.parsed_dag_nodes, sym.parsed_dag_nodes);
    table::mem(
        "RSS after parse (VmRSS)",
        saf.rss_after_parse_kib,
        sym.rss_after_parse_kib,
    );

    print_stage(
        "Phase 2: Compilation (parsed expression)",
        &format!("Phase 3: Evaluation (parsed, {EVAL_WARMUP} warmup, {EVAL_SAMPLES}×{EVAL_BATCH})"),
        &saf.parsed,
        &sym.parsed,
        None,
    );

    table::header(
        &format!("Phase 4: Differentiation (d/d{VAR_NAME})"),
        "Metric",
    );
    table::dur("Diff time", saf.diff_time, Some(sym.diff_time));
    table::count(
        "Derivative DAG nodes",
        saf.deriv_dag_nodes,
        sym.deriv_dag_nodes,
    );
    table::mem(
        "RSS after diff (VmRSS)",
        saf.rss_after_diff_kib,
        sym.rss_after_diff_kib,
    );

    print_stage(
        "Phase 5: Compilation (derivative expression)",
        &format!(
            "Phase 6: Evaluation (derivative, {EVAL_WARMUP} warmup, {EVAL_SAMPLES}×{EVAL_BATCH})"
        ),
        &saf.deriv,
        &sym.deriv,
        Some((saf.diff_time, sym.diff_time)),
    );

    let saf_p_nat = saf.parsed.total_native_compile().expect("saf native");
    let saf_d_nat = saf.deriv.total_native_compile().expect("saf native");

    table::header("Summary", "Stage");
    table::dur("Parse", saf.parse_time, Some(sym.parse_time));
    table::dur(
        "Parsed compile (VM)",
        saf.parsed.total_vm_compile(),
        Some(sym.parsed.total_vm_compile()),
    );
    table::dur(
        "Parsed compile (Native)",
        saf_p_nat,
        sym.parsed.total_native_compile(),
    );
    table::dur(
        "Parsed eval — VM (med)",
        saf.parsed.vm_eval.median,
        Some(sym.parsed.vm_eval.median),
    );
    table::dur(
        "Parsed eval — Native (med)",
        saf.parsed.native_eval.expect("saf nat").median,
        sym.parsed.native_eval.map(|s| s.median),
    );
    table::dur(
        &format!("Differentiate (d/d{VAR_NAME})"),
        saf.diff_time,
        Some(sym.diff_time),
    );
    table::dur(
        "Deriv compile (VM)",
        saf.deriv.total_vm_compile(),
        Some(sym.deriv.total_vm_compile()),
    );
    table::dur(
        "Deriv compile (Native)",
        saf_d_nat,
        sym.deriv.total_native_compile(),
    );
    table::dur(
        "Deriv pipeline (Diff+VM)",
        saf.diff_time + saf.deriv.total_vm_compile(),
        Some(sym.diff_time + sym.deriv.total_vm_compile()),
    );
    table::dur(
        "Deriv pipeline (Diff+Nat)",
        saf.diff_time + saf_d_nat,
        sym.deriv.total_native_compile().map(|t| sym.diff_time + t),
    );
    table::dur(
        "Deriv eval — VM (med)",
        saf.deriv.vm_eval.median,
        Some(sym.deriv.vm_eval.median),
    );
    table::dur(
        "Deriv eval — Native (med)",
        saf.deriv.native_eval.expect("saf nat").median,
        sym.deriv.native_eval.map(|s| s.median),
    );
    table::mem("Peak Memory (VmHWM)", saf.peak_rss_kib, sym.peak_rss_kib);
}

fn print_stage(
    compile_title: &str,
    eval_title: &str,
    saf: &StageReport,
    sym: &StageReport,
    diff_times: Option<(Duration, Duration)>,
) {
    let saf_tot_nat = saf.total_native_compile().expect("saf total native");

    table::header(compile_title, "Metric");
    eprintln!("  Timings");
    table::row(
        "  Simplify (compilation)",
        &saf.simplify_time.map_or_else(|| "—".to_owned(), fmt_dur),
        "—",
        "—",
    );
    table::dur(
        "  VM compile / build",
        saf.vm_compile_time,
        Some(sym.vm_compile_time),
    );
    table::dur(
        "  Native JIT lower",
        saf.native_lower_time.expect("saf lower"),
        sym.native_lower_time,
    );
    table::dur(
        "  Total VM (+ simp)",
        saf.total_vm_compile(),
        Some(sym.total_vm_compile()),
    );
    table::dur(
        "  Total Native (+ simp)",
        saf_tot_nat,
        sym.total_native_compile(),
    );

    eprintln!("  Artifacts & Memory");
    if let (Some(raw), Some(simp)) = (saf.raw_dag_nodes, saf.simp_dag_nodes) {
        table::row(
            "  DAG nodes (raw → simp)",
            &format!("{} → {}", fmt_count(raw), fmt_count(simp)),
            "—",
            "—",
        );
    }
    table::count(
        "  VM instructions",
        Some(saf.vm_instructions),
        Some(sym.vm_instructions),
    );
    table::count("  Registers", saf.registers, sym.registers);
    table::count("  Native code (bytes)", saf.native_bytes, sym.native_bytes);
    table::mem(
        "  RSS after compile (VmRSS)",
        saf.rss_after_compile_kib,
        sym.rss_after_compile_kib,
    );

    if let Some((sd, yd)) = diff_times {
        eprintln!("  End-to-End Pipeline (Diff + Compile)");
        table::dur(
            "  Diff + VM",
            sd + saf.total_vm_compile(),
            Some(yd + sym.total_vm_compile()),
        );
        table::dur(
            "  Diff + Native JIT",
            sd + saf_tot_nat,
            sym.total_native_compile().map(|t| yd + t),
        );
    }

    table::header(eval_title, "Metric");
    table::eval_group("VM vs VM", saf.vm_eval, Some(sym.vm_eval));
    let saf_nat = saf.native_eval.expect("saf native eval");
    table::eval_group("Native JIT vs Native JIT", saf_nat, sym.native_eval);

    eprintln!("  Verification");
    table::row(
        "  Value (VM)",
        &format!("{:.6}", saf.vm_eval.value),
        &format!("{:.6}", sym.vm_eval.value),
        &fmt_rel_diff(saf.vm_eval.value, sym.vm_eval.value),
    );
    let (sym_nat_val, nat_err) = sym.native_eval.map_or_else(
        || {
            (
                "—".to_owned(),
                fmt_rel_diff(saf_nat.value, sym.vm_eval.value),
            )
        },
        |sn| {
            (
                format!("{:.6}", sn.value),
                fmt_rel_diff(saf_nat.value, sn.value),
            )
        },
    );
    table::row(
        "  Value (Native JIT)",
        &format!("{:.6}", saf_nat.value),
        &sym_nat_val,
        &nat_err,
    );
}

fn print_single_engine(engine: &str, r: &EngineReport) {
    table::banner(&format!("Isolated Benchmark: {engine}"));
    eprintln!(
        "Input: {FILE_PATH} ({} chars) | Params: {} | Diff var: {VAR_NAME}",
        fmt_count(r.expr_len),
        PARAM_NAMES.len(),
    );
    let rows: [(&str, String); 11] = [
        ("Parse", fmt_dur(r.parse_time)),
        ("Parsed compile (VM)", fmt_dur(r.parsed.total_vm_compile())),
        (
            "Parsed compile (Nat)",
            r.parsed
                .total_native_compile()
                .map_or_else(|| "—".to_owned(), fmt_dur),
        ),
        ("Parsed eval VM (p50)", fmt_dur(r.parsed.vm_eval.median)),
        (
            "Parsed eval Nat (p50)",
            r.parsed
                .native_eval
                .map_or_else(|| "—".to_owned(), |s| fmt_dur(s.median)),
        ),
        (&format!("Diff (d/d{VAR_NAME})"), fmt_dur(r.diff_time)),
        ("Deriv compile (VM)", fmt_dur(r.deriv.total_vm_compile())),
        (
            "Deriv compile (Nat)",
            r.deriv
                .total_native_compile()
                .map_or_else(|| "—".to_owned(), fmt_dur),
        ),
        ("Deriv eval VM (p50)", fmt_dur(r.deriv.vm_eval.median)),
        (
            "Deriv eval Nat (p50)",
            r.deriv
                .native_eval
                .map_or_else(|| "—".to_owned(), |s| fmt_dur(s.median)),
        ),
        (
            "Peak Memory (VmHWM)",
            r.peak_rss_kib.map_or_else(|| "—".to_owned(), fmt_mem_kib),
        ),
    ];
    for (label, val) in rows {
        eprintln!("  {label:<24} {val}");
    }
}

// ============================================================================
// Data Model & Compact Positional Wire Format
// ============================================================================

#[derive(Clone, Copy)]
struct EvalStats {
    median: Duration,
    mean: Duration,
    std_dev: Duration,
    min: Duration,
    p95: Duration,
    value: f64,
}

impl EvalStats {
    fn from_samples(samples: &mut [f64], value: f64) -> Self {
        samples.sort_by(f64::total_cmp);
        let n_f64 = f64::from(u32::try_from(samples.len()).expect("sample count fits u32"));
        let mean = samples.iter().sum::<f64>() / n_f64;
        let variance = if samples.len() > 1 {
            samples.iter().map(|&x| (x - mean).powi(2)).sum::<f64>() / (n_f64 - 1.0)
        } else {
            0.0
        };
        let pct = |q: f64| {
            let last = samples.len() - 1;
            let pos = q * f64::from(u32::try_from(last).expect("len fits u32"));
            #[expect(
                clippy::as_conversions,
                clippy::cast_possible_truncation,
                clippy::cast_sign_loss,
                reason = "pos is bounded in [0, samples.len() - 1]"
            )]
            let lo = pos.floor() as usize;
            let hi = (lo + 1).min(last);
            let frac = pos - f64::from(u32::try_from(lo).expect("index fits u32"));
            Duration::from_secs_f64(frac.mul_add(samples[hi] - samples[lo], samples[lo]))
        };
        Self {
            median: pct(0.50),
            mean: Duration::from_secs_f64(mean),
            std_dev: Duration::from_secs_f64(variance.sqrt()),
            min: Duration::from_secs_f64(samples[0]),
            p95: pct(0.95),
            value,
        }
    }

    fn encode(self) -> String {
        format!(
            "{},{},{},{},{},{}",
            self.median.as_nanos(),
            self.mean.as_nanos(),
            self.std_dev.as_nanos(),
            self.min.as_nanos(),
            self.p95.as_nanos(),
            self.value.to_bits()
        )
    }

    fn decode(raw: &str) -> Self {
        let mut p = raw.split(',');
        let mut d = || Duration::from_nanos(p.next().expect("eval field").parse().expect("ns"));
        let (median, mean, std_dev, min, p95) = (d(), d(), d(), d(), d());
        let bits: u64 = p.next().expect("bits").parse().expect("u64");
        Self {
            median,
            mean,
            std_dev,
            min,
            p95,
            value: f64::from_bits(bits),
        }
    }
}

#[derive(Clone, Copy)]
struct StageReport {
    simplify_time: Option<Duration>,
    vm_compile_time: Duration,
    native_lower_time: Option<Duration>,
    raw_dag_nodes: Option<usize>,
    simp_dag_nodes: Option<usize>,
    vm_instructions: usize,
    registers: Option<usize>,
    native_bytes: Option<usize>,
    vm_eval: EvalStats,
    native_eval: Option<EvalStats>,
    rss_after_compile_kib: Option<u64>,
}

impl StageReport {
    fn total_vm_compile(&self) -> Duration {
        self.simplify_time
            .unwrap_or(Duration::ZERO)
            .saturating_add(self.vm_compile_time)
    }

    fn total_native_compile(&self) -> Option<Duration> {
        self.native_lower_time
            .map(|l| self.total_vm_compile().saturating_add(l))
    }

    fn encode(&self) -> String {
        format!(
            "{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
            enc_opt(self.simplify_time.map(|d| d.as_nanos())),
            self.vm_compile_time.as_nanos(),
            enc_opt(self.native_lower_time.map(|d| d.as_nanos())),
            enc_opt(self.raw_dag_nodes),
            enc_opt(self.simp_dag_nodes),
            self.vm_instructions,
            enc_opt(self.registers),
            enc_opt(self.native_bytes),
            self.vm_eval.encode(),
            self.native_eval
                .map_or_else(|| "-".to_owned(), EvalStats::encode),
            enc_opt(self.rss_after_compile_kib),
        )
    }

    fn decode(line: &str) -> Self {
        let mut f = line.split('|');
        let mut next = || f.next().expect("stage field");
        Self {
            simplify_time: dec_opt::<u64>(next()).map(Duration::from_nanos),
            vm_compile_time: Duration::from_nanos(next().parse().expect("vm ns")),
            native_lower_time: dec_opt::<u64>(next()).map(Duration::from_nanos),
            raw_dag_nodes: dec_opt(next()),
            simp_dag_nodes: dec_opt(next()),
            vm_instructions: next().parse().expect("insns"),
            registers: dec_opt(next()),
            native_bytes: dec_opt(next()),
            vm_eval: EvalStats::decode(next()),
            native_eval: match next() {
                "-" => None,
                s => Some(EvalStats::decode(s)),
            },
            rss_after_compile_kib: dec_opt(next()),
        }
    }
}

struct EngineReport {
    expr_len: usize,
    parse_time: Duration,
    parsed_dag_nodes: Option<usize>,
    rss_after_parse_kib: Option<u64>,
    parsed: StageReport,
    diff_time: Duration,
    deriv_dag_nodes: Option<usize>,
    rss_after_diff_kib: Option<u64>,
    deriv: StageReport,
    peak_rss_kib: Option<u64>,
}

impl EngineReport {
    fn record_peak_rss(mut self) -> Self {
        self.peak_rss_kib = [
            proc_kib("VmHWM:"),
            self.rss_after_parse_kib,
            self.parsed.rss_after_compile_kib,
            self.rss_after_diff_kib,
            self.deriv.rss_after_compile_kib,
        ]
        .into_iter()
        .flatten()
        .max();
        self
    }

    fn encode(&self) -> String {
        format!(
            "{}|{}|{}|{}|{}|{}|{}|{}\n{}\n{}",
            self.expr_len,
            self.parse_time.as_nanos(),
            enc_opt(self.parsed_dag_nodes),
            enc_opt(self.rss_after_parse_kib),
            self.diff_time.as_nanos(),
            enc_opt(self.deriv_dag_nodes),
            enc_opt(self.rss_after_diff_kib),
            enc_opt(self.peak_rss_kib),
            self.parsed.encode(),
            self.deriv.encode(),
        )
    }

    fn decode(text: &str) -> Self {
        let mut lines = text.lines();
        let mut f = lines.next().expect("header line").split('|');
        let mut next = || f.next().expect("header field");
        Self {
            expr_len: next().parse().expect("len"),
            parse_time: Duration::from_nanos(next().parse().expect("parse ns")),
            parsed_dag_nodes: dec_opt(next()),
            rss_after_parse_kib: dec_opt(next()),
            diff_time: Duration::from_nanos(next().parse().expect("diff ns")),
            deriv_dag_nodes: dec_opt(next()),
            rss_after_diff_kib: dec_opt(next()),
            peak_rss_kib: dec_opt(next()),
            parsed: StageReport::decode(lines.next().expect("parsed stage line")),
            deriv: StageReport::decode(lines.next().expect("deriv stage line")),
        }
    }
}

fn enc_opt<T: core::fmt::Display>(val: Option<T>) -> String {
    val.map_or_else(|| "-".to_owned(), |v| v.to_string())
}

fn dec_opt<T: core::str::FromStr>(raw: &str) -> Option<T>
where
    T::Err: core::fmt::Debug,
{
    (raw != "-").then(|| raw.parse().expect("valid field"))
}

// ============================================================================
// Measurement, OS Memory & Formatting Helpers
// ============================================================================

fn load_expression_file(path: &str) -> Option<String> {
    let beside = Path::new(env!("CARGO_MANIFEST_DIR")).join(path);
    let resolved = if Path::new(path).exists() {
        PathBuf::from(path)
    } else if beside.exists() {
        beside
    } else {
        eprintln!(
            "Error: {path} not found in working directory or beside manifest ({}).",
            beside.display()
        );
        return None;
    };
    Some(fs::read_to_string(&resolved).expect("Failed to read expression file"))
}

fn proc_kib(field: &str) -> Option<u64> {
    let status = fs::read_to_string("/proc/self/status").ok()?;
    status.lines().find_map(|line| {
        line.strip_prefix(field)?
            .split_whitespace()
            .next()?
            .parse()
            .ok()
    })
}

fn measure_eval(mut eval_once: impl FnMut() -> f64) -> EvalStats {
    let mut last = 0.0;
    for _ in 0..EVAL_WARMUP {
        last = black_box(eval_once());
    }
    let mut samples = Vec::with_capacity(EVAL_SAMPLES);
    for _ in 0..EVAL_SAMPLES {
        let t = Instant::now();
        for _ in 0..EVAL_BATCH {
            last = black_box(eval_once());
        }
        samples.push(t.elapsed().as_secs_f64() / f64::from(EVAL_BATCH));
    }
    EvalStats::from_samples(&mut samples, last)
}

const fn dur_scale(d: Duration) -> (f64, &'static str) {
    let ns = d.as_nanos();
    if ns < 1_000 {
        (1e9, "ns")
    } else if ns < 999_995 {
        (1e6, "µs")
    } else if ns < 999_995_000 {
        (1e3, "ms")
    } else {
        (1.0, "s")
    }
}

fn fmt_dur(d: Duration) -> String {
    let (scale, unit) = dur_scale(d);
    match unit {
        "ns" => format!("{}ns", d.as_nanos()),
        "s" => format!("{:.3}s", d.as_secs_f64()),
        _ => format!("{:.2}{unit}", d.as_secs_f64() * scale),
    }
}

fn fmt_mem_kib(kib: u64) -> String {
    #[expect(
        clippy::as_conversions,
        clippy::cast_precision_loss,
        reason = "displaying KiB RSS as MiB to 2 decimal places"
    )]
    let mib = (kib as f64) / 1024.0;
    format!("{mib:.2} MiB")
}

fn fmt_count(n: usize) -> String {
    let digits = n.to_string();
    let bytes = digits.as_bytes();
    let mut out = String::with_capacity(bytes.len() + bytes.len() / 3);
    for (idx, &byte) in bytes.iter().enumerate() {
        if idx > 0 && (bytes.len() - idx).is_multiple_of(3) {
            out.push(',');
        }
        out.push(char::from(byte));
    }
    out
}

fn fmt_speedup(saf: Duration, sym: Duration) -> String {
    let saf_secs = saf.as_secs_f64();
    if saf_secs == 0.0 {
        return "∞".to_owned();
    }
    let ratio = sym.as_secs_f64() / saf_secs;
    if ratio >= 99.95 {
        format!("{ratio:.0}×")
    } else if ratio >= 9.995 {
        format!("{ratio:.1}×")
    } else {
        format!("{ratio:.2}×")
    }
}

fn fmt_rel_diff(value: f64, reference: f64) -> String {
    let err = (value - reference).abs() / reference.abs().max(1.0);
    if err == 0.0 {
        "0 (exact)".to_owned()
    } else {
        format!("{err:.2e}")
    }
}

// ============================================================================
// Table Rendering
// ============================================================================

mod table {
    use core::time::Duration;

    use super::{EvalStats, dur_scale, fmt_count, fmt_dur, fmt_mem_kib, fmt_speedup};

    const LABEL_W: usize = 28;
    const COL_W: usize = 20;
    const SPEEDUP_W: usize = 12;
    const WIDTH: usize = LABEL_W + 2 + COL_W + 2 + COL_W + 2 + SPEEDUP_W;

    pub fn banner(title: &str) {
        let prefix = format!("═══ {title} ");
        let pad = WIDTH.saturating_sub(prefix.chars().count());
        eprintln!("\n{prefix}{}", "═".repeat(pad));
    }

    pub fn header(title: &str, first_col: &str) {
        banner(title);
        eprintln!(
            "{first_col:<LABEL_W$}  {:>COL_W$}  {:>COL_W$}  {:>SPEEDUP_W$}",
            "SymbAnaFis", "Symbolica", "vs Sym"
        );
        eprintln!("{}", "─".repeat(WIDTH));
    }

    pub fn row(label: &str, saf: &str, sym: &str, speedup: &str) {
        eprintln!("{label:<LABEL_W$}  {saf:>COL_W$}  {sym:>COL_W$}  {speedup:>SPEEDUP_W$}");
    }

    pub fn dur(label: &str, saf: Duration, sym: Option<Duration>) {
        let (sym_s, spd) = sym.map_or_else(
            || ("—".to_owned(), "—".to_owned()),
            |s| (fmt_dur(s), fmt_speedup(saf, s)),
        );
        row(label, &fmt_dur(saf), &sym_s, &spd);
    }

    pub fn count(label: &str, saf: Option<usize>, sym: Option<usize>) {
        row(
            label,
            &saf.map_or_else(|| "—".to_owned(), fmt_count),
            &sym.map_or_else(|| "—".to_owned(), fmt_count),
            "—",
        );
    }

    pub fn mem(label: &str, saf_kib: Option<u64>, sym_kib: Option<u64>) {
        let ratio = match (saf_kib, sym_kib) {
            (Some(a), Some(b)) if a > 0 => {
                #[expect(
                    clippy::as_conversions,
                    clippy::cast_precision_loss,
                    reason = "displaying memory ratio between KiB measurements"
                )]
                let r = (b as f64) / (a as f64);
                if r >= 9.995 {
                    format!("{r:.1}× less")
                } else if r >= 1.0 {
                    format!("{r:.2}× less")
                } else {
                    format!("{:.2}× more", 1.0 / r)
                }
            }
            _ => "—".to_owned(),
        };
        row(
            label,
            &saf_kib.map_or_else(|| "—".to_owned(), fmt_mem_kib),
            &sym_kib.map_or_else(|| "—".to_owned(), fmt_mem_kib),
            &ratio,
        );
    }

    pub fn eval_group(title: &str, saf: EvalStats, sym: Option<EvalStats>) {
        let fmt_pm = |s: EvalStats| {
            let (scale, unit) = dur_scale(s.mean);
            let (m, sd) = (
                s.mean.as_secs_f64() * scale,
                s.std_dev.as_secs_f64() * scale,
            );
            if unit == "ns" {
                format!("{m:.0} ± {sd:.0}ns")
            } else if m >= 100.0 {
                format!("{m:.1} ± {sd:.1}{unit}")
            } else {
                format!("{m:.2} ± {sd:.2}{unit}")
            }
        };
        let fmt_rng = |s: EvalStats| {
            let (scale, unit) = dur_scale(s.p95);
            let (lo, hi) = (s.min.as_secs_f64() * scale, s.p95.as_secs_f64() * scale);
            if unit == "ns" {
                format!("{lo:.0}..{hi:.0}ns")
            } else if hi >= 100.0 {
                format!("{lo:.1}..{hi:.1}{unit}")
            } else {
                format!("{lo:.2}..{hi:.2}{unit}")
            }
        };

        eprintln!("  {title}");
        dur("  Median (p50)", saf.median, sym.map(|s| s.median));
        let (sym_pm, spd_pm) = sym.map_or_else(
            || ("—".to_owned(), "—".to_owned()),
            |s| (fmt_pm(s), fmt_speedup(saf.mean, s.mean)),
        );
        row("  Mean ± σ", &fmt_pm(saf), &sym_pm, &spd_pm);
        row(
            "  Min..p95",
            &fmt_rng(saf),
            &sym.map_or_else(|| "—".to_owned(), fmt_rng),
            "—",
        );
    }
}
