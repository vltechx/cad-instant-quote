// The live progress list: registering → uploading → uploaded → analyzing → analyzed.

import type { FileStatus } from '../api/types';
import type { UploadStage } from '../api/files';

const STEPS = ['Registering', 'Uploading', 'Uploaded', 'Analyzing', 'Analyzed'] as const;

export type Progress =
  | { kind: 'upload'; stage: UploadStage; percent?: number }
  | { kind: 'file'; status: FileStatus }
  | { kind: 'error'; stage: UploadStage }; // registering or uploading failed

type StepState = 'done' | 'active' | 'pending' | 'failed';

/** Index of the step in progress (or the last one, when everything is done). */
function activeIndex(progress: Progress): number {
  if (progress.kind !== 'file') return progress.stage === 'registering' ? 0 : 1;
  const byStatus: Record<FileStatus, number> = { awaiting_upload: 2, uploaded: 3, analyzing: 3, analyzed: 4, failed: 3 };
  return byStatus[progress.status];
}

function stepState(index: number, progress: Progress): StepState {
  const active = activeIndex(progress);
  const failed = progress.kind === 'error' || (progress.kind === 'file' && progress.status === 'failed');
  const finished = progress.kind === 'file' && progress.status === 'analyzed';
  if (index < active || (finished && index === active)) return 'done';
  if (index === active) return failed ? 'failed' : 'active';
  return 'pending';
}

const ICON: Record<StepState, string> = { done: '✓', active: '●', pending: '○', failed: '✕' };

export function StatusSteps({ progress }: { progress: Progress }) {
  return (
    <ol className="steps" aria-label="Progress">
      {STEPS.map((label, index) => {
        const state = stepState(index, progress);
        const percent = progress.kind === 'upload' && index === 1 && state === 'active' ? progress.percent : undefined;
        return (
          <li key={label} className={`step step-${state}`}>
            <span className="step-icon" aria-hidden="true">
              {ICON[state]}
            </span>
            {label}
            {percent !== undefined && <span className="muted"> {percent}%</span>}
          </li>
        );
      })}
    </ol>
  );
}
