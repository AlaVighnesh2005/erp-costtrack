import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";

export default function ReplacePlanRowsDialog({ open, onClose, onReplace }) {
  return <AlertDialog open={open} onOpenChange={(next) => { if (!next) onClose(); }}>
    <AlertDialogContent>
      <AlertDialogHeader>
        <AlertDialogTitle>Replace the current rows?</AlertDialogTitle>
        <AlertDialogDescription>Loading the published plan will replace the rows you entered or changed for this date.</AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogCancel>Keep my entries</AlertDialogCancel>
        <AlertDialogAction onClick={onReplace}>Replace rows</AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>;
}
