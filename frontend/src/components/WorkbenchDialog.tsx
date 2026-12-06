import { useEffect, useId, useRef, type ReactNode } from 'react';
import { X } from 'lucide-react';

export default function WorkbenchDialog({ title, onClose, children, wide = false }: {
  title: string; onClose: () => void; children: ReactNode; wide?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  return <dialog className={`wb-dialog ${wide ? 'wb-dialog-wide' : ''}`} ref={dialog} aria-labelledby={titleId}
    onCancel={(event) => { event.preventDefault(); onClose(); }}
    onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="wb-dialog-frame">
      <div className="wb-dialog-head">
        <h2 id={titleId}>{title}</h2><button type="button" className="wb-icon" aria-label="Close dialog" onClick={onClose}><X size={19} /></button>
      </div>
      {children}
    </div>
  </dialog>;
}
