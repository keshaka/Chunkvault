import { useEffect, useRef, type ReactNode } from "react";

interface Props {
  title: string;
  className?: string;
  onClose: () => void;
  children: ReactNode;
}

export function Dialog({ title, className, onClose, children }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => {
      element?.close();
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      className={className}
      aria-label={title}
      onCancel={(event) => {
        // React also passes on the event of a dialog that was opened from this one.
        if (event.target !== event.currentTarget) return;
        event.preventDefault(); // React removes the dialog itself
        onClose();
      }}
    >
      {children}
    </dialog>
  );
}
