//! Architecture-independent liveness analysis, Belady register allocation,
//! and native machine-code lowering.

#[cfg(target_arch = "x86_64")]
use super::FusedMemOperand;
use super::{
    ArchBackend, Combine, FloatPrecision, Fold, Fused, HwReg, InlineBinary, InlineUnary,
    Instruction, NativeLayout, Operation, ProgramData, Trampolines,
};

use complex::ComplexEmitter;
use regalloc::RealEmitter;

mod calls;
mod complex;
mod driver;
mod liveness;
mod real;
mod regalloc;

pub use driver::NativeEmitter;
pub use liveness::LivenessPlan;
