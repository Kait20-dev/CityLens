export const isHls = (src: string) => /\.m3u8(?:[?#]|$)/i.test(src);
export function overlayBox(image: {width:number;height:number}, viewport:{width:number;height:number}) {
  const scale=image.width>0&&image.height>0?Math.min(viewport.width/image.width,viewport.height/image.height):0;
  const width=image.width*scale,height=image.height*scale;
  return {width,height,left:(viewport.width-width)/2,top:(viewport.height-height)/2,right:'auto',bottom:'auto'};
}
