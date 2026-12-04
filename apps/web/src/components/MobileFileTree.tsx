import React from "react";
import { FileTreePane } from "./sidebar/FileTreePane";

export interface MobileFileTreeProps {
  className?: string;
}

export const MobileFileTree = React.memo<MobileFileTreeProps>(({ className }) => (
  <FileTreePane variant="mobile" className={className} />
));
